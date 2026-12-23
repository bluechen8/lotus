#!/usr/bin/env python3
"""Flatten a design and PARTITION it into Lotus tasks.

    vl2lotus_part.py <Vtop.xml> <Top> <out_prefix> [--max-args N] [--max-stmts N] [--reg-init FILE]

One task per module was the wrong granularity twice over: the tasks were far
too large, and a parent that both drives and consumes a child forms a two-node
cycle, which Lotus rejects outright (`Rank graph is not a DAG`).

So: flatten the hierarchy away, then pack combinational nets into tasks **in
topological order**.  Because a task only ever closes over nets that are
already produced, every cross-task edge points forward -- the task graph is a
DAG by construction, not by luck.  Registers are Reg edges (cycleDelta 1) and
are what carry state across a cycle.
"""
import sys, os, re, collections
# NOTE(claude): radiance-gemmini nests expressions far deeper than the BOOM
# designs; the default 1000-frame limit overflows while building them.
sys.setrecursionlimit(200000)
import flatten as FL
import bitslice
QS, DS = FL.QS, FL.DS
PARTIAL_WIDE = os.environ.get('PARTIAL_WIDE', '0') == '1'
# Prototype frontend passes (default OFF; the shipped emits use neither):
#   LEVELPACK=1  level-aware packing: never pack logic that would delay a task
#   GENTREE=1    rebuild linear priority-mux / associative chains as trees
LEVELPACK = os.environ.get('LEVELPACK') == '1'
GENTREE = os.environ.get('GENTREE', '0') not in ('', '0')   # 1|all, mux, assoc

V = FL.V
ctype, is_wide, nwords, native, rmw = V.ctype, V.is_wide, V.nwords, V.native, V.rmw


def _level_pack(units, cost, weight, max_args, max_stmts, outname, depsof, K=8, recipes=None,
                rec_budget=None, pweight=None, reg_budget=None, memset=None):
    """Pack units into tasks WITHOUT false dependences.

    The greedy accumulator packs consecutive units in DFS order, so a task often
    holds the end of one cone and the start of an unrelated one; it fires when
    BOTH sets of inputs have arrived, which delays the second cone.  Here every
    task (bin) has a fixed `ready` level -- the latest level among its external
    inputs -- and a unit may join a bin only if that cannot delay anything:

      chain  the unit reads a value the bin produces, and its OTHER inputs are
             ready no later than the bin's (the chain then runs inside one task)
      peer   the unit's inputs are ready at exactly the bin's level

    Otherwise it opens a new bin at level ready+1.  A unit never raises a bin's
    `ready`, so levels are fixed when a bin opens and every edge between bins
    goes from a lower to a strictly higher level: the result is acyclic and
    sorting by level gives a topological task order.  Unit level = task hops,
    so the task-graph depth equals the longest chain of true dependences between
    tasks (modulo the undersized-task folding, which LEVELPACK restricts to
    same-level neighbours).
    """
    avail, binof = {}, {}
    bins = []          # [kind, nodes, prodset, sub, ready, level, joinable]
    peers = collections.defaultdict(list)       # (kind, ready) -> bin indices
    for unit in units:
        usub = {}
        if isinstance(unit, tuple):
            unit, usub = unit
        kind = 'n' if unit[0][0] == 'net' else 's'
        uprod = {outname(nd) for nd in unit}
        ext = set()
        for nd in unit: ext |= depsof(nd)
        ext -= uprod
        lv = {d: avail[d] for d in ext if d in avail}
        ready = max(lv.values(), default=0)
        cands = []
        if not usub:
            for b in {binof[d] for d in lv if d in binof}:
                B = bins[b]
                if not B[6] or B[0] != kind: continue
                other = max((l for d, l in lv.items() if binof.get(d) != b), default=0)
                if other <= B[4]: cands.append((0, b))
            for b in peers.get((kind, ready), [])[-K:]:
                if bins[b][6]: cands.append((1, b))
        best = None
        for pri, b in cands:
            B = bins[b]
            if len(B[1]) + len(unit) > max_stmts: continue
            ins, outs = cost(B[1] + list(unit), B[2] | uprod)
            if pweight is not None:
                # registers as Lotus will allocate them (narrow values from the
                # same producer share a 32-bit register), against the hardware 15
                w = pweight(ins, outs, binof)
                if w > reg_budget: continue
            else:
                w = weight(ins, outs)
                if w > max_args: continue
            # Lotus caps how many consumer tasks one task feeds (RECIPES_PER_TASK).
            # Fuller tasks have more outputs, so bound the estimated fan-out too.
            if recipes is not None and recipes(B[1] + list(unit), B[2] | uprod, ins, binof) > rec_budget:
                continue
            # No new memory welds: lotus_exec puts a memory's (or pointer-passed
            # wide value's) writer and ALL its readers on one tile, so a task that
            # touches two of them welds both groups onto the same tile.  gemmini-64
            # showed it: peer joins grew the largest welded group from 2,941 to
            # 5,355 pointer values and the single hot tile slowed every cycle.
            if memset is not None:
                um = memset(unit); bm = B[7]
                if um and bm and not (um <= bm or bm <= um):
                    continue
            if best is None or (pri, w) < best[0]: best = ((pri, w), b)
        if best is not None:
            b = best[1]; B = bins[b]
            B[1] = B[1] + list(unit); B[2] |= uprod
            if memset is not None: B[7] = B[7] | memset(unit)
        else:
            b = len(bins)
            # a unit with a private rename (ABSORB) must stay alone
            bins.append([kind, list(unit), set(uprod), dict(usub), ready, ready + 1, not usub,
                         set(memset(unit)) if memset is not None else set()])
            if not usub: peers[(kind, ready)].append(b)
        for p in uprod:
            avail[p] = bins[b][5]; binof[p] = b
    order = sorted(range(len(bins)), key=lambda b: (bins[b][5], b))
    nlev = {nd: bins[b][5] for b in range(len(bins)) for nd in bins[b][1]}
    return [(bins[b][1], bins[b][3]) for b in order], nlev


def regcost(F, n):
    """registers an argument occupies on a 32-bit Lotus core -- a 64-bit value
    is two, a W<5> is five.  Budgeting by ARG COUNT undercounts badly."""
    b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else None
    if b in F.mems: return 1                      # passed by pointer
    w = F.width.get(n, F.width.get(b, 32))
    if w > 64 and PARTIAL_WIDE: return 1          # also a pointer
    return max(1, (w + 31) // 32)


def partition(F, max_args, max_stmts, cost_model='args'):
    prod = {}                                  # produced name -> node
    nodes = []
    for n in F.assigns:
        if n in F.regs or n in F.mems: continue
        nodes.append(('net', n)); prod[n] = ('net', n)
    for r in F.regs:
        nodes.append(('reg', r)); prod[r + DS] = ('reg', r)
    for m in F.mems:
        nodes.append(('mem', m)); prod[m + DS] = ('mem', m)

    def outname(nd):
        return nd[1] if nd[0] == 'net' else nd[1] + DS

    def depsof(nd):
        if nd[0] == 'net': return F.deps[nd[1]]
        # a flop's body always starts `d = q;`, so it reads its own state
        return F.regdeps[nd[1]] | {nd[1] + QS}

    # NOTE(claude): ONEMEM -- forbid a task from touching more than one MEMORY.
    # lotus_exec unions a memory's writer with all its readers onto one tile, so
    # a task spanning N memories WELDS their N supernodes together.  gemmini-64
    # has 2,575 memories of 128 bytes each -- already finely banked -- yet 975
    # task functions touch 4 memories and some touch 8, which transitively fuses
    # them into one blob needing 15,442 argument words against a tile's 8,192.
    # Splitting by memory breaks the weld: the pieces communicate by ordinary
    # dataflow edges, which may cross tiles freely.  Costs more tasks and turns
    # task-local values back into arguments, so it is opt-in.
    ONEMEM = os.environ.get('ONEMEM') == '1'
    _memcache = {}

    # NOTE(claude): one memory X spawns MANY nets -- X_Qq, X_Dd, and a port net
    # per access: X_MPORT_addr, X_MPORT_en, X_<port>_MPORT_data, ...  Measured on
    # gemmini-64: 7,267 memory vars for 2,575 arrays, 2.8 each.  Mapping only the
    # _Qq/_Dd suffixes (the first version of this) left every port net invisible,
    # so a task touching two memories THROUGH THEIR PORTS slipped past the
    # ONEMEM guard and the supernode did not move at all.  The base is always a
    # PREFIX, so strip trailing _tokens until one hits F.mems.
    _mbase = {}

    def membase(d):
        r = _mbase.get(d, 0)
        if r != 0 or d in _mbase: return r
        r = None
        # NOTE(claude): lotus_exec marks EVERY pointer-passed arg as is_mem
        # (`if in_acc == "PARTIAL": var.is_mem = True`), and is_mem is what
        # forces co-location.  Under PARTIAL_WIDE a value over 64 bits is passed
        # by pointer, so a wide VALUE welds its producer to all its consumers
        # exactly like a memory does.  gemmini-64 has 4,146 such args (1,690
        # W<16>, 1,171 W<64>) against 7,662 real memory args -- and they are why
        # the memory-only versions of this guard never moved the blob at all.
        if PARTIAL_WIDE and F.width.get(d, 0) > 64:
            r = '#wide:' + d
        elif d in F.mems:
            r = d
        else:
            for suf in (QS, DS):
                if d.endswith(suf) and d[:-len(suf)] in F.mems:
                    r = d[:-len(suf)]; break
            if r is None:
                i = len(d)
                while True:
                    i = d.rfind('_', 0, i)
                    if i <= 0: break
                    if d[:i] in F.mems:
                        r = d[:i]; break
        _mbase[d] = r
        return r

    def memsof(nl):
        s = set()
        for nd in nl:
            if nd[0] == 'mem':
                s.add(nd[1])
            for d in depsof(nd):
                b = membase(d)
                if b is not None: s.add(b)
        return s

    def unit_mems(u):
        k = tuple(u)
        r = _memcache.get(k)
        if r is None:
            r = memsof(u); _memcache[k] = r
        return r

    # topological order over the combinational nets
    comb = [nd for nd in nodes if nd[0] == 'net']
    state, order = {}, []
    for start in comb:
        if state.get(start): continue
        stack = [(start, iter(sorted(depsof(start))))]
        state[start] = 1
        while stack:
            nd, it = stack[-1]
            adv = None
            for d in it:
                p = prod.get(d)
                if p is None or p[0] != 'net': continue
                st = state.get(p, 0)
                if st == 0: adv = p; break
                if st == 1: F.skipped['comb loop'] += 1     # real comb loop
            if adv is not None:
                state[adv] = 1
                stack.append((adv, iter(sorted(depsof(adv)))))
            else:
                state[nd] = 2; order.append(nd); stack.pop()

    # place each register/memory update right after its last input
    idx = {nd: i for i, nd in enumerate(order)}
    tail = collections.defaultdict(list)
    for nd in nodes:
        if nd[0] == 'net': continue
        k = max((idx.get(prod.get(d), -1) for d in depsof(nd)
                 if prod.get(d, ('x',))[0] == 'net'), default=-1)
        tail[k].append(nd)
    seq = list(tail[-1])
    for i, nd in enumerate(order):
        seq.append(nd)
        seq.extend(tail[i])

    consumers = collections.defaultdict(set)
    for nd in nodes:
        for d in depsof(nd):
            consumers[d].add(nd)
    topout = {n for n, _ in F.top_out}

    # Merge each maximal fanout-free cone into one unit.  A node whose value is
    # read by exactly one consumer belongs WITH that consumer: keeping them
    # apart turns a private temporary into a task argument, and the decoder
    # term reduction ends up a single node with 31 of them.  A cone has no
    # external readers by construction, so merging it cannot create a cycle.
    fanout = {d: len(cs) for d, cs in consumers.items()}
    assigned, clusters = {}, []
    for nd in reversed(seq):
        if nd in assigned: continue
        if nd[0] != 'net':
            # a flop update never shares a task with logic (one-edge-per-pair),
            # so it is its own unit and absorbs nothing
            assigned[nd] = True; clusters.append([nd]); continue
        cone, stack = [nd], [nd]
        assigned[nd] = True
        while stack and len(cone) < max_stmts:
            cur = stack.pop()
            for d in sorted(depsof(cur)):
                p = prod.get(d)
                if p is None or p[0] != 'net' or p in assigned or d in topout:
                    continue
                fanout[d] -= 1
                if fanout[d] <= 0:
                    assigned[p] = True; cone.append(p); stack.append(p)
        clusters.append(cone)
    pos = {nd: i for i, nd in enumerate(seq)}
    clusters = [sorted(c, key=lambda x: pos[x]) for c in clusters]
    clusters.sort(key=lambda c: pos[c[-1]])
    seq_units = clusters

    # A node can read more nets than a task may hold -- the decoder's term
    # reduction reads 31.  Its producers are combinational, so RECOMPUTE them
    # inside the task under a private name: the values stop being arguments,
    # and a duplicate write is avoided by the rename.
    def absorb(nd, budget, cap=64):
        nodes, sub = [nd], {}
        ins = set(depsof(nd))
        outs = {outname(nd)}
        while weight(ins, outs) > budget and len(nodes) < cap:
            best = None
            for d in sorted(ins):
                p = prod.get(d)
                if p is None or p[0] != 'net' or p in nodes: continue
                gain = weight(depsof(p) - ins, set()) - regcost(F, d)
                if best is None or gain < best[0]: best = (gain, d, p)
            # gain 0 is worth taking: absorbing the first term of a shared
            # cone breaks even, and every later one is then free
            if best is None or best[0] > 0: break
            _g, d, p = best
            nodes.insert(0, p)
            sub[d] = d + '__c'
            F.width[d + '__c'] = F.width.get(d, F.width.get(d[:-len(QS)], 32))
            ins.discard(d); ins |= (depsof(p) - ins)
        return nodes, sub

    tasks, cur, curprod = [], [], set()
    def cost(nl, pr):
        ins = set()
        for nd in nl: ins |= depsof(nd)
        ins -= pr
        outs = {p for p in pr
                if p in topout or not p.endswith(QS) and (
                    p.endswith(DS) or any(c not in nl for c in consumers[p]))}
        return ins, outs

    def weight(ins, outs):
        if cost_model == 'args':
            return len(ins) + len(outs)
        return sum(regcost(F, n) for n in ins) + sum(regcost(F, n) for n in outs)
    # a cone is a PREFERENCE: if it does not fit on its own, fall back to
    # packing its nodes one at a time
    units = []
    for c in seq_units:
        ins_c, outs_c = cost(c, {outname(nd) for nd in c})
        _cone_ok = weight(ins_c, outs_c) <= max_args
        if _cone_ok and os.environ.get('ONEMEM') == '1' and len(memsof(c)) > 1:
            _cone_ok = False          # cone spans memories: split it
        units.append(c if _cone_ok else None)
        if units[-1] is None:
            units.pop()
            for nd in c:
                ins1, outs1 = cost([nd], {outname(nd)})
                # (producer recomputation used to live here; it made the
                #  partition WORSE than expression splitting and could not be
                #  made safe when a task read both the original and the copy)
                # NOTE(claude): DISABLED (`if False`).  absorb() implements producer
                # recomputation -- duplicating a producer's statements inside its
                # consumer so the value stops being an argument/edge.  The cost
                # model is sound (it refuses any move that costs registers), and
                # the motivation is right: a dependency hop costs ~100+ cycles of
                # token flight while a duplicated statement costs ~1, and cores sit
                # idle 93% of the time on largeboom-1c.  It is off for two reasons
                # recorded when it was tried: (1) it measured WORSE than expression
                # splitting, and (2) it is UNSAFE when a task reads both the
                # original net and the recomputed copy -- `sub` renames reads, but
                # nothing guarantees every read inside the task is substituted.
                # (2) is the blocker; fixing it means proving the rename is total.
                # NOTE: caveat on (1) -- the splitter passes it lost to are OFF for
                # BOOM (see lotus_work_asic/FLAGS.md), so that comparison may not
                # hold for the designs we care about.  ABSORB_ALL=1 exists to flip
                # the budget to 0 if this is ever re-enabled, but it has NO EFFECT
                # while this branch is dead.
                if os.environ.get('ABSORB') == '1':
                    _ab = 0 if os.environ.get('ABSORB_ALL') == '1' else max_args
                    units.append(absorb(nd, _ab))
                else:
                    units.append([nd])

    # UNITSTATS=1: report fanout-free-cone sizes (analysis only; no effect on output).
    if os.environ.get('UNITSTATS') == '1':
        import sys as _s, statistics as _st
        netc = [c for c in seq_units if c[0][0] == 'net']
        seqc = [c for c in seq_units if c[0][0] != 'net']
        kept = {id(u) for u in units if isinstance(u, list)}
        split = [c for c in netc if id(c) not in kept and len(c) > 1]
        sz = sorted(len(c) for c in netc); nn = sum(sz)
        q = lambda p: sz[min(len(sz) - 1, int(p * len(sz)))]
        bk = [(1, 1), (2, 2), (3, 4), (5, 8), (9, 16), (17, 32), (33, 10**9)]
        hist = ' '.join(f"{lo}-{hi if hi < 10**9 else 'max'}:{sum(1 for s in sz if lo <= s <= hi)/len(sz):.1%}/{sum(s for s in sz if lo <= s <= hi)/nn:.1%}" for lo, hi in bk)
        print(f"[unitstats] net nodes {nn:,}  reg/mem updates {len(seqc):,}  net cones {len(sz):,}  "
              f"mean {nn/len(sz):.2f}  median {q(0.5)}  p90 {q(0.9)}  p99 {q(0.99)}  max {sz[-1]}  "
              f"node-weighted mean {sum(s*s for s in sz)/nn:.2f}  nodes in multi-node cones {sum(s for s in sz if s > 1)/nn:.1%}  "
              f"cones at stmt cap {sum(1 for s in sz if s >= max_stmts):,}  cones split for budget {len(split):,} ({sum(len(c) for c in split)/nn:.1%} of nodes)  "
              f"final units {len(units):,}", file=_s.stderr)
        print(f"[unitstats] size buckets (share of cones / share of nodes): {hist}", file=_s.stderr)
        rc = [len(consumers.get(outname(nd), ())) for nd in nodes if nd[0] == 'net']
        rq = [len(consumers.get(r + QS, ())) for r in F.regs]
        fb = [(0, 0), (1, 1), (2, 2), (3, 6), (7, 64), (65, 10**9)]
        fh = lambda xs: ' '.join(f"{lo}{'' if lo == hi else '-' + (str(hi) if hi < 10**9 else 'max')}:{sum(1 for x in xs if lo <= x <= hi)/len(xs):.1%}" for lo, hi in fb)
        print(f"[unitstats] readers per net value: {fh(rc)}  mean {sum(rc)/len(rc):.2f}", file=_s.stderr)
        if rq: print(f"[unitstats] readers per register value (_Qq): {fh(rq)}  mean {sum(rq)/len(rq):.2f}", file=_s.stderr)
        if os.environ.get('UNITSTATS_EXIT') == '1': _s.exit(0)

    # Chain-aware ordering.  `units` is in topological order, which lays out
    # nodes of the SAME depth next to each other -- so the accumulator below
    # packs work that runs in PARALLEL and the dependence chain barely
    # shortens (measured: 5.5 nodes/task overall but only 1.33 along the
    # critical path, 608 gate levels -> 456 task levels).
    #
    # Packing a CHAIN is also cheaper: a run a->b->c inside one task needs
    # only its entry and exit as arguments, every intermediate becomes a
    # local.  Packing parallel nodes needs an argument for each.  So the old
    # order was the expensive choice AND the one that kept the graph deep.
    #
    # Re-emit the same units in a still-topological order that prefers to
    # follow a successor of the unit just placed, picking the successor with
    # the greatest height (longest remaining path) so the critical path stays
    # contiguous.  Set CHAINPACK=0 to restore the old order.
    # MEASURED NEGATIVE RESULT -- default OFF.  On rocket this made task depth
    # WORSE (109 -> 198).  The premise was that the packer groups parallel work;
    # it does not.  Boom's critical-path tasks already hold 12.7 of 15 registers
    # (40% at the cap) so chaining further is blocked by the ABI, not by order;
    # rocket already achieves 4.86 nodes/task along its critical path.
    # Set CHAINPACK=1 to re-enable for experiments.
    if os.environ.get('CHAINPACK', '0') != '0' and units:
        import heapq
        unodes = [u[0] if isinstance(u, tuple) else u for u in units]
        owner = {}
        for i, nl in enumerate(unodes):
            for nd in nl: owner[outname(nd)] = i
        preds = [set() for _ in units]
        succs = [set() for _ in units]
        for i, nl in enumerate(unodes):
            own = {outname(nd) for nd in nl}
            for nd in nl:
                for d in depsof(nd):
                    j = owner.get(d)
                    if j is not None and j != i and d not in own:
                        preds[i].add(j); succs[j].add(i)
        # height = longest path to a sink, over the unit DAG (reverse topo)
        height = [1] * len(units)
        for i in range(len(units) - 1, -1, -1):
            for j in succs[i]:
                if height[j] + 1 > height[i]: height[i] = height[j] + 1
        indeg = [len(preds[i]) for i in range(len(units))]
        ready = [(-height[i], i) for i in range(len(units)) if indeg[i] == 0]
        heapq.heapify(ready)
        order_u, placed = [], [False] * len(units)
        cur_i = None
        while len(order_u) < len(units):
            nxt = None
            if cur_i is not None:
                # prefer a successor of the unit just placed: that is the chain
                best_h = -1
                for j in succs[cur_i]:
                    if not placed[j] and indeg[j] == 0 and height[j] > best_h:
                        best_h, nxt = height[j], j
            if nxt is None:
                while ready:
                    _h, j = heapq.heappop(ready)
                    if not placed[j] and indeg[j] == 0: nxt = j; break
                if nxt is None:
                    nxt = next(j for j in range(len(units)) if not placed[j] and indeg[j] == 0)
            placed[nxt] = True; order_u.append(nxt); cur_i = nxt
            for j in succs[nxt]:
                indeg[j] -= 1
                if indeg[j] == 0: heapq.heappush(ready, (-height[j], j))
        assert len(order_u) == len(units)
        units = [units[i] for i in order_u]

    cursub = {}
    packed = []
    cur_n, prod_n, sub_n = [], set(), {}      # combinational accumulator
    cur_s, prod_s, sub_s = [], set(), {}      # register/memory accumulator
    mems_n, mems_s = set(), set()
    # LEVELPACK=1 replaces the greedy accumulator below with _level_pack(): a
    # unit only joins a task when that cannot delay anything in it (see there).
    for unit in ([] if LEVELPACK else units):
        usub = {}
        if isinstance(unit, tuple):
            unit, usub = unit
        if usub:
            # the rename is private to THIS unit's nodes; packing it with other
            # units would rewrite their reads of the same value to a copy that
            # has not been computed yet, so give it a task of its own
            if cur_n: packed.append((cur_n, sub_n)); cur_n, prod_n, sub_n = [], set(), {}
            if cur_s: packed.append((cur_s, sub_s)); cur_s, prod_s, sub_s = [], set(), {}
            packed.append((list(unit), dict(usub)))
            continue
        # Lotus permits ONE data edge per producer/consumer pair, and a register
        # write is cycleDelta 1 while a wire is 0.  A task that mixed the two
        # would send both kinds of edge to the same consumer, so keep register
        # and memory updates in tasks of their own.
        # TWO accumulators, one per kind.  A task may not mix nets with
        # register/memory updates (different cycleDelta on the same
        # producer/consumer pair), but flop updates may pack with EACH OTHER.
        # With a single accumulator the interleaved unit order tripped `mixed`
        # on nearly every step, so all 15k flops ended up alone -- which is
        # what produced the spike of 2-register tasks.
        isnet = unit[0][0] == 'net'
        cur, curprod, cursub = (cur_n, prod_n, sub_n) if isnet else (cur_s, prod_s, sub_s)
        # a flop reads combinational nets: anything it depends on that is still
        # sitting unflushed in the net accumulator must be emitted first
        if not isnet and cur_n:
            need = set()
            for nd in unit: need |= depsof(nd)
            if need & prod_n:
                packed.append((cur_n, sub_n)); cur_n, prod_n, sub_n = [], set(), {}
        curmems = mems_n if isnet else mems_s
        umems = unit_mems(unit) if ONEMEM else set()
        trial, tp = cur + unit, curprod | {outname(nd) for nd in unit}
        ins, outs = cost(trial, tp)
        if cur and (weight(ins, outs) > max_args or len(trial) > max_stmts
                    or (ONEMEM and len(curmems | umems) > 1)):
            packed.append((cur, cursub))
            cur, curprod, cursub = list(unit), {outname(nd) for nd in unit}, dict(usub)
            curmems = set(umems)
        else:
            cur, curprod = trial, tp
            cursub = dict(cursub); cursub.update(usub)
            curmems = curmems | umems
        if isnet: cur_n, prod_n, sub_n, mems_n = cur, curprod, cursub, curmems
        else:     cur_s, prod_s, sub_s, mems_s = cur, curprod, cursub, curmems
    if cur_n: packed.append((cur_n, sub_n))
    if cur_s: packed.append((cur_s, sub_s))
    _nlev = {}
    if LEVELPACK:
        # Estimated recipes of a task: per output, its readers outside the task,
        # capped at FOGROUP (a net with more readers gets a fan-out buffer tree,
        # which bounds its share).  A register write also feeds the readers of its
        # _Qq value.  Counting reader NODES, not tasks, over-estimates: safe side.
        _lp_grp = max(2, int(os.environ.get('FOGROUP', '6')))
        _lp_budget = int(os.environ.get('LP_RECIPES', '56'))
        def _lp_recipes(nl, pr, ins=(), binof=None):
            # Lotus gives a task one recipe per out-edge: data edges to its
            # consumers AND the order edges lotus_exec adds back to every task
            # it reads from (add_order_edges rule 5) plus one to itself.
            nls, tot = set(nl), 0
            for p in pr:
                cs = set(consumers.get(p, ()))
                if p.endswith(DS): cs |= set(consumers.get(p[:-len(DS)] + QS, ()))
                k = sum(1 for c in cs if c not in nls)
                if k: tot += min(k, _lp_grp)
            prods, unknown = set(), 0
            for n in ins:
                b = n[:-len(QS)] if n.endswith(QS) else None
                if b is None and n not in prod: continue           # undriven port / constant
                q = (binof or {}).get(n) if b is None else (binof or {}).get(b + DS)
                if q is None: unknown += 1
                else: prods.add(q)
            return tot + len(prods) + unknown + 1
        # LP_PACKREGS=1: budget registers the way lotus_exec allocates them
        # (DoAlloc.try_packing_one): two values share a 32-bit register only if
        # they have the SAME producer task and fit in 4 bytes together.  All of a
        # task's outputs share its producer.  Values that will be re-routed
        # through fan-out buffers (> FOGROUP readers) get a new producer later,
        # so they are counted unpacked; memories and wide values are pointers.
        _lp_pack = os.environ.get('LP_PACKREGS') == '1'
        _lp_maxregs = int(os.environ.get('LP_MAXREGS', '15'))
        def _lp_bytes(n):
            b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else n
            if b in F.mems: return None
            w = F.width.get(n, F.width.get(b, 32))
            if w > 64: return None if PARTIAL_WIDE else (w + 31) // 32 * 4
            return 1 if w <= 8 else 2 if w <= 16 else 4 if w <= 32 else 8
        def _lp_fit(sizes):
            regs, small = 0, []
            for s in sizes:
                if s is None: regs += 1                  # pointer argument
                elif s > 4: regs += (s + 3) // 4
                else: small.append(s)
            bins_ = []
            for s in sorted(small, reverse=True):         # first-fit decreasing
                for i, u in enumerate(bins_):
                    if u + s <= 4: bins_[i] += s; break
                else: bins_.append(s)
            return regs + len(bins_)
        def _lp_pweight(ins, outs, binof):
            # Exactly what lotus_exec's register allocator does (alloc() +
            # DoAlloc.allocVar / pack / try_packing_one):
            #  * only INPUTS (and memory / pointer arguments) get registers; a
            #    task's full outputs are delivered by recipes and take none
            #  * each input takes ceil(bytes/4) registers, tagged with its producer
            #  * packing repeatedly takes the register with the FEWEST bytes and
            #    merges it into the fullest same-producer register it fits in;
            #    the first time that smallest register has no partner, it STOPS
            # Inputs that will be re-routed through fan-out buffers get a new
            # producer later, so each is given a producer of its own (no packing).
            regs, ptrs, uniq = [], set(), 0
            for n in ins:
                s = _lp_bytes(n)
                b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else n
                if s is None:                       # memory or wide pointer
                    ptrs.add(b); continue
                if n.endswith(QS):
                    prod = binof.get(b + DS)
                else:
                    prod = binof.get(n)
                if prod is None or len(consumers.get(n, ())) > _lp_grp:
                    uniq += 1; prod = ('u', uniq)
                while s > 0:
                    use = min(s, 4); regs.append([prod, use]); s -= use
            for n in outs:                          # memory writes pass a pointer
                if _lp_bytes(n) is None:
                    ptrs.add(n[:-len(DS)] if n.endswith(DS) else n)
            # lotus_exec's packing is order-dependent: it always tries the FIRST
            # smallest register and stops at the first one without a same-producer
            # partner (one unpackable 1-byte input blocks all packing; argument order
            # and fan-out renaming are only fixed after this pass).  So by default
            # count inputs UNPACKED -- exactly what lotus_exec allocates before
            # packing, which packing can only lower -- so allocation can never fail.
            while os.environ.get('LP_LOTUSPACK') == '1' and len(regs) + len(ptrs) > _lp_maxregs:
                ci = min(range(len(regs)), key=lambda i: regs[i][1]) if regs else None
                if ci is None: break
                pi = None
                for i, (p, u) in enumerate(regs):
                    if i == ci or p != regs[ci][0] or u + regs[ci][1] > 4: continue
                    if pi is None or u > regs[pi][1]: pi = i
                if pi is None: break
                regs[pi][1] += regs[ci][1]; del regs[ci]
            return len(regs) + len(ptrs)
        # Pointer arguments of a unit, exactly the ones lotus_exec marks is_mem and
        # co-locates: memory arrays (_Qq read / _Dd write) and, under PARTIAL_WIDE,
        # values over 64 bits.  Ordinary memory port nets are plain wires: no weld.
        _lp_pc = {}
        def _lp_ptrs(u):
            k = tuple(u)
            r = _lp_pc.get(k)
            if r is None:
                r = set()
                for nd in u:
                    if nd[0] == 'mem': r.add(nd[1])
                    for d in list(depsof(nd)) + [outname(nd)]:
                        b = d[:-len(QS)] if (d.endswith(QS) or d.endswith(DS)) else d
                        if b in F.mems: r.add(b)
                        elif PARTIAL_WIDE and F.width.get(d, F.width.get(b, 0)) > 64: r.add('#w:' + b)
                _lp_pc[k] = r
            return r
        if _lp_pack:
            _lp_budget = int(os.environ.get('LP_RECIPES', '62'))
        packed, _nlev = _level_pack(units, cost, weight, max_args, max_stmts, outname, depsof,
                                    recipes=_lp_recipes, rec_budget=_lp_budget,
                                    pweight=_lp_pweight if _lp_pack else None,
                                    reg_budget=_lp_maxregs,
                                    memset=_lp_ptrs if os.environ.get('LP_NOWELD', '1') != '0' else None)
    def _lev(nl):
        return max((_nlev.get(nd, 0) for nd in nl), default=0)
    def _lp_weld(a, b):
        # True if folding a and b would weld two different memory/pointer groups
        if not LEVELPACK or os.environ.get('LP_NOWELD', '1') == '0': return False
        A, B = _lp_ptrs(a), _lp_ptrs(b)
        return bool(A) and bool(B) and not (A <= B or B <= A)
    cur = []
    tasks = packed

    # Lotus asserts every task holds more than one register.  Rather than
    # relax the packing rules (which would mix flops and logic in one task and
    # break the one-edge-per-pair rule), fold an undersized task into an
    # adjacent one OF THE SAME KIND -- adjacent in topological order, so the
    # merge is safe.
    def kind(t): return t[0][0][0] == 'net'
    def finalize(nl, sub):
        pr = {outname(nd) for nd in nl}
        absorbed = set(sub)                 # recomputed here under a private name
        ins = set()
        for nd in nl: ins |= depsof(nd)
        ins -= pr
        outs = {p for p in (pr - absorbed)
                if p in topout or not p.endswith(QS) and (
                    p.endswith(DS) or any(c not in nl for c in consumers[p]))}
        locals_ = (pr - absorbed - outs) | {sub[a] for a in absorbed}
        return [nl, sorted(ins), sorted(outs), locals_, dict(sub)]

    # Lotus asserts every task holds more than one register.  Check this on the
    # FINAL argument lists -- recomputed inputs drop out of them -- and fold an
    # undersized task into an adjacent one of the same kind.
    # Lotus folds away inputs that are never written (our top-level ports), so
    # those do not occupy a register either.
    driven = set()
    for nl, _sub in tasks:
        driven |= {outname(nd) for nd in nl}
    driven |= {r + QS for r in F.regs} | {m + QS for m in F.mems}

    # A net whose whole cone is literals is a constant to Lotus, and a task
    # with only constant inputs gets no registers at all -- which makes its
    # statistics divide by zero.
    constnet = set()
    changed = True
    while changed:
        changed = False
        for n, al in F.assigns.items():
            if n in constnet or n in F.regs or n in F.mems: continue
            if all(d in constnet for d in F.deps.get(n, ())):
                constnet.add(n); changed = True

    def has_live_in(ins):
        # Lotus divides by a task's input byte count when reporting stats, so a
        # task whose inputs are all constant-folded top-level ports makes it
        # divide by zero
        return any(n in driven and n not in constnet for n in ins)

    def nedges(ins, outs):
        # a flop's _Qq input and _Dd output are ONE Lotus edge, so a task with
        # two arguments can still hold a single register
        def edge(n):
            b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else n
            return b if (b in F.regs or b in F.mems) else n
        def is_reg_arg(n):
            # a memory, or a wide value passed as a pointer, occupies no register
            b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else n
            if b in F.mems: return False
            return not (PARTIAL_WIDE and F.width.get(n, F.width.get(b, 32)) > 64)
        # Count only register-like arguments: a memory (or a wide value passed
        # as a pointer) does not occupy a register, and a flop's _Qq/_Dd pair
        # is one edge.
        return len({edge(n) for n in ins if n in driven and is_reg_arg(n)}
                   | {edge(n) for n in outs if is_reg_arg(n)})

    # Fold undersized tasks into a neighbour of the same kind -- backwards
    # first, then forwards for the ones with no earlier neighbour.
    items = [(list(nl), dict(sub)) for nl, sub in tasks]
    out_items = []
    _fold_reject = [0]
    for nl, sub in items:
        e = finalize(nl, sub)
        if nedges(e[1], e[2]) >= 2 and has_live_in(e[1]):
            out_items.append((nl, sub)); continue
        if not e[2]:
            continue                                   # dead logic
        prev_ok = False
        if out_items and (out_items[-1][0][0][0] == 'net') == (nl[0][0] == 'net'):
            pn, ps = out_items[-1]
            cand = finalize(pn + nl, {**ps, **sub})
            prev_ok = (weight(set(cand[1]), set(cand[2])) <= max_args
                       and has_live_in(cand[1]))
            # NOTE(claude): ONEMEM -- a memory contributes NO register (see
            # is_reg_arg), so a task that only writes a memory is always
            # "undersized" and always lands here.  Its only same-kind neighbour
            # is another memory task, which re-welds two supernodes and undoes
            # the split: measured on gemmini-64, ONEMEM alone took the worst
            # task from 8 memories to 2 but left 2,587 two-memory tasks, and a
            # chain of those fuses the graph just as well.  Refuse a fold that
            # GROWS the memory set; the forward pass below then gets a chance.
            if prev_ok and ONEMEM:
                if len(memsof(pn + nl)) > 1:
                    prev_ok = False
                    _fold_reject[0] += 1
            # LEVELPACK: folding tasks of different levels makes the earlier one
            # wait for the later one's inputs -- the false dependence this mode
            # exists to avoid.  Same-level folds are free.
            if prev_ok and LEVELPACK and _lev(pn) != _lev(nl):
                prev_ok = False
            # ...and never re-weld memory groups that _level_pack kept apart
            if prev_ok and LEVELPACK and _lp_weld(pn, nl):
                prev_ok = False
        if prev_ok:
            pn, ps = out_items[-1]
            ps.update(sub); out_items[-1] = (pn + nl, ps)
        else:
            out_items.append((nl, sub))
    fwd, pend = [], None
    for nl, sub in out_items:
        if pend is not None:
            s2 = dict(pend[1]); s2.update(sub)
            cand = finalize(pend[0] + nl, s2)
            # same ONEMEM guard as the backward pass above
            _mok = not ONEMEM or len(memsof(pend[0] + nl)) <= 1
            if LEVELPACK and _lev(pend[0]) != _lev(nl): _mok = False
            if LEVELPACK and _lp_weld(pend[0], nl): _mok = False
            if ((pend[0][0][0] == 'net') == (nl[0][0] == 'net')
                    and _mok
                    and weight(set(cand[1]), set(cand[2])) <= max_args):
                nl, sub, pend = pend[0] + nl, s2, None
            else:
                fwd.append(pend); pend = None
        e = finalize(nl, sub)
        if (nedges(e[1], e[2]) < 2 or not has_live_in(e[1])) and e[2]:
            pend = (nl, sub); continue
        fwd.append((nl, sub))
    if pend is not None: fwd.append(pend)

    # NOTE(claude): final budget enforcement.  More than half of radiance's
    # over-limit tasks (2,354 of 2,468) sat at EXACTLY one register over the
    # cap with several nodes in them -- packing overruns, not wide expressions.
    # They come from the stages that run after the accumulator (the undersize
    # merges, and above all the filler input below, which is added with no
    # regard for the budget).  Rather than patch each one, enforce the cap at
    # the end: cut a task that is still over into a prefix and a suffix.  The
    # nodes are in topological order, so any prefix/suffix cut is legal, and
    # the budget charged here INCLUDES the filler register the task will need,
    # so the filler loop below can no longer push it back over.
    def _cheap_fill(n):
        # NOTE(claude): a filler must add BOTH a register AND a Lotus edge.
        # A memory or a wide PARTIAL argument is passed as a pointer: `nedges`
        # does not count it, so the loop below kept asking for another one and
        # overran the budget by exactly the extra fillers (radiance's last two
        # over-limit tasks were all-wide tasks that took three).
        b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else n
        if b in F.mems: return False
        return F.width.get(n, F.width.get(b, 32)) <= 32

    def _nfill(ins, outs):
        """how many filler inputs the loop below will append to this task.

        It is not always one: `nedges` ignores memories and wide pointer
        arguments, so a task made only of those starts at zero edges and takes
        TWO fillers.  Charging the right number here is what keeps the filler
        loop from pushing a task back over the cap.
        """
        k = 0 if has_live_in(ins) else 1
        return min(4, max(k, 2 - nedges(ins, outs)))

    def _tcost(nl, sub):
        e = finalize(nl, sub)
        return weight(set(e[1]), set(e[2])) + _nfill(e[1], e[2])

    def _enforce(nl, sub):
        if len(nl) < 2 or sub or _tcost(nl, sub) <= max_args:
            return [(nl, sub)]
        best = None
        for k in range(1, len(nl)):
            m = max(_tcost(nl[:k], {}), _tcost(nl[k:], {}))
            if best is None or m < best[0]: best = (m, k)
        k = best[1]
        return _enforce(nl[:k], {}) + _enforce(nl[k:], {})

    # LP_PACKREGS tasks were sized against the hardware's own register model
    # (inputs only, Lotus packing); re-checking them with weight(ins, outs) here
    # would cut them back apart with same-level edges.  lotus_exec still checks.
    if os.environ.get('NOENFORCE') != '1' and not (LEVELPACK and os.environ.get('LP_PACKREGS') == '1'):
        fwd = [t for nl, sub in fwd for t in _enforce(nl, sub)]

    # Anything still undersized could not merge (both neighbours are of the
    # other kind).  Give it a filler input -- any value an earlier task already
    # produced.  It costs one register and makes the task legal; Lotus requires
    # more than one register per task.
    out, seen_out = [], []
    _lp_fill = ([r + QS for r in sorted(F.regs) if _cheap_fill(r + QS)]
                if LEVELPACK else [])
    _lp_ix = [0]
    for nl, sub in fwd:
        e = finalize(nl, sub)
        if not (e[1] or e[2]):
            continue
        # keep adding fillers until the task really holds two registers: a
        # task that started with NO live inputs needs two, not one
        for _try in range(4):
            if nedges(e[1], e[2]) >= 2 and has_live_in(e[1]): break
            # NOTE(claude): prefer a filler that costs exactly one register and
            # really is an edge; _tcost above budgets one register per filler.
            fill = None
            if LEVELPACK and _lp_fill:
                # a flop's current value is ready before any task runs (level 0):
                # a filler drawn from it can never delay this task, whereas the
                # most recently produced value below usually sits deep in the graph.
                # Rotate through the flops so no single one gains a fan-out large
                # enough to need a buffer tree (which would add depth back).
                for _k in range(len(_lp_fill)):
                    c = _lp_fill[_lp_ix[0] % len(_lp_fill)]; _lp_ix[0] += 1
                    if c not in e[1] and c not in e[2]: fill = c; break
            if fill is None:
                fill = next((p for p in reversed(seen_out)
                         if p not in e[1] and p not in e[2] and p in driven
                         and p not in constnet and _cheap_fill(p)), None)
            if fill is None:
                fill = next((p for p in reversed(seen_out)
                             if p not in e[1] and p not in e[2] and p in driven
                             and p not in constnet), None)
            if fill is None and F.regs:
                # a flop's current value is always a real register and can
                # never be constant-folded, so it is a safe last resort
                fill = next((r + QS for r in sorted(F.regs)
                             if (r + QS) not in e[1] and (r + QS) not in e[2]
                             and _cheap_fill(r + QS)), None)
            if fill is None: break
            e[1] = sorted(set(e[1]) | {fill})
        out.append(e)
        seen_out.extend(e[2])
    return out



_IDENT = re.compile(r'[A-Za-z_]\w*')


def _buf_width(F, n):
    """Width of the net a fanout buffer copies.

    NOTE(claude): this used to be `F.width.get(orig, 32)`.  `F.width` is keyed by
    the BASE net name, but with XCYCLE=1 the buffered net is a register READ,
    `X_Qq`, which is not a key -- so every buffer for a register silently fell
    back to 32 bits.  On largeboom that declared 345 of 27,094 buffers narrower
    than their source (e.g. the 64-bit TileLink `cam_a_0_bits_data_Qq` and
    BOOM's `f4_idx_Qq`), truncating the upper bits in both the Lotus tasks and
    the reference executor.  Validation did not catch it because 20,000 cycles
    never drove a value past bit 31 on those particular nets.
    """
    if n in F.width: return F.width[n]
    for suf in (QS, DS):
        if n.endswith(suf) and n[:-len(suf)] in F.width:
            return F.width[n[:-len(suf)]]
    return 32


def add_fanout_buffers(F, tasks, limit=None, group=None, max_args=14):
    """Bound how many consumers one task feeds, by copying widely-read nets
    through a tree of buffer tasks.

    Lotus emits a `recipe` per (consumer task, argument group) and caps them at
    RECIPES_PER_TASK.  The previous version built a STAR, not a tree: every
    buffer read the original net, so a net with 4000 readers gave its producer
    ~1000 buffer consumers and 1032 recipes.  This builds a real tree -- each
    node feeds at most `group` children, so fanout is bounded at every level
    and depth is log_group(readers).
    """
    limit = limit or int(os.environ.get('FOLIMIT', '58'))
    group = max(2, group or int(os.environ.get('FOGROUP', '6')))
    added = [0]

    owner = {}
    for i, t in enumerate(tasks):
        for p in t[2]:
            owner[p] = i
            # A register/memory is WRITTEN as X_Dd and READ as X_Qq, so the
            # cross-cycle edge was invisible here and never buffered -- which is
            # why a widely-read flop gave its writer 1032 recipes against a
            # limit of 63.  Point the _Qq name at the task that drives _Dd.
            # NOT the cross-cycle edge.  Mapping X_Qq to the task that drives
            # X_Dd does bound the recipe count, but it shifts results ~3 cycles
            # late (299 mismatches from cycle 10480) -- the buffer chain depth
            # shows up as delay somewhere the reference executor and the RTL
            # disagree about.  Left out until that is understood; the
            # consequence is that a widely-read flop still gives its writer far
            # more than RECIPES_PER_TASK recipes, which is what blocks BOOM.
            # Registers only: a MEMORY's _Qq is an array, and a buffer for it
            # would be declared at a scalar width -- the generated code then
            # subscripts a uint32_t and does not compile.
            if (os.environ.get('XCYCLE', '0') == '1' and p.endswith(DS)
                    and p[:-len(DS)] not in F.mems):
                owner.setdefault(p[:-len(DS)] + QS, i)
    readers = collections.defaultdict(set)
    for j, t in enumerate(tasks):
        for n in t[1]:
            i = owner.get(n)
            if i is not None and i != j: readers[n].add(j)

    # NOTE(claude): FODEBUG=<substring> explains why one net was or was not
    # buffered.  radiance has a Reg read by 720 tasks that emerged unbuffered
    # (776 recipes vs a 63 limit); every hypothesis from static reading said it
    # should have been buffered, so the pass has to be asked directly.
    _fdbg = os.environ.get('FODEBUG')
    if _fdbg:
        import sys as _s
        for _n in sorted(set(list(owner.keys()) + list(readers.keys()))):
            if _fdbg not in _n: continue
            print(f"[FODEBUG] net={_n}", file=_s.stderr)
            print(f"[FODEBUG]   owner={owner.get(_n)}  readers={len(readers.get(_n,()))}"
                  f"  endswithQS={_n.endswith(QS)}  endswithDS={_n.endswith(DS)}"
                  f"  inMems={_n in F.mems}  group={group}  limit={limit}", file=_s.stderr)
        # also: is the base name present as any task output at all?
        _base = _fdbg
        _outs = [i for i,t in enumerate(tasks) for q in t[2] if _base in q]
        print(f"[FODEBUG] tasks with an output containing '{_base}': {len(_outs)}", file=_s.stderr)
        for i in _outs[:5]:
            print(f"[FODEBUG]   task {i} outs={[q for q in tasks[i][2] if _base in q]}", file=_s.stderr)

    insert = collections.defaultdict(list)       # producer index -> buffer tasks

    nfan = {}                                  # buffer -> direct consumer count

    def attach(src, targets, prod, g):
        """Point `targets` (consumer task indices) at `src`, inserting buffer
        tasks so no node feeds more than `g` consumers.

        `g` differs by level.  The FIRST level is sized by the producer's total
        across all of its buffered nets, because Lotus counts recipes per TASK:
        a task with 8 buffered outputs at 40 each is 320 recipes against a limit
        of 63.  Deeper levels are buffer tasks with a single output, so they can
        use the full per-node budget."""
        if len(targets) <= g:
            for j in targets:
                tasks[j][4][orig] = src
                tasks[j][1] = sorted(set(tasks[j][1]) - {orig} | {src})
            return len(targets)
        per = (len(targets) + g - 1) // g
        n = 0
        for k in range(0, len(targets), per):
            part = targets[k:k + per]
            b = f"{orig}__fo{added[0]}"; added[0] += 1
            F.width[b] = _buf_width(F, orig)
            insert[prod].append([[('buf', src, b)], [src], [b], set(), {}])
            nfan[b] = attach(b, part, prod, group)
            n += 1
        return n

    # Count EVERY net a task drives that has readers, not just the ones over
    # the group threshold.  Sizing by the buffered nets alone left the common
    # case untouched: a task with 30 outputs read by 3 tasks each feeds 90
    # consumers, no single net is large, and nothing was buffered -- which is
    # why halving the limit moved the worst case only 122 -> 96.
    nbuf = collections.Counter()
    for n in readers:
        if len(readers[n]) > group and n in owner:
            nbuf[-1 if n.endswith(QS) else owner[n]] += 1

    for orig in sorted(readers):
        R = sorted(readers[orig])
        # Only nets above the group threshold.  Buffering the small ones too
        # bounds the per-task count better in theory but breaks results the
        # same way deep trees do (334 mismatches from cycle 10271), so the
        # threshold stays until that is understood.
        if len(R) <= group: continue
        # A _Qq value is the PREVIOUS cycle's, available before any task runs,
        # and its consumers may sit anywhere in the task order.  Buffering it
        # after the _Dd producer put the copy behind some of its readers, which
        # then read an undriven net (582 mismatches from cycle 206).  These
        # buffers go at the very front instead.
        prod = -1 if orig.endswith(QS) else owner[orig]
        first = max(2, limit // max(1, nbuf[prod]))
        attach(orig, R, prod, first)

    if not insert: return tasks

    # Pack buffers together.  They were emitted one per task, which on BOOM left
    # 27,108 of 52,251 tasks (52%) as single 2-register copies.  A packed task is
    # bounded by BOTH budgets: registers (a buffer costs one in + one out) and
    # recipes (its total consumer count, capped by RECIPES_PER_TASK).
    rlim = int(os.environ.get('FOPACKREG', str(max_args)))
    clim = int(os.environ.get('FOPACKREC', '62'))

    # depth of each buffer in its tree (1 = reads the original net)
    bdepth = {}
    for lst in insert.values():
        for t in lst:
            _k, src, b = t[0][0]
            bdepth[b] = bdepth.get(src, 0) + 1

    def pack(bufs):
        outl, cur, ins, outs, rec, made = [], [], set(), set(), 0, set()
        if LEVELPACK:
            # LEVELPACK: one task only ever holds buffers of the SAME tree depth.
            # The greedy pack let a depth-k buffer of one net share a task with a
            # depth-(k+1) buffer of another, chaining unrelated trees: on
            # rocket-16c/32c that built a 365-hop path out of reset copies.
            bufs = sorted(bufs, key=lambda t: bdepth[t[0][0][2]])
        curd = None
        for t in bufs:
            _k, src, b = t[0][0]
            # never pack a buffer with the buffer that feeds it
            split = src in made
            if LEVELPACK:
                split = split or (curd is not None and bdepth[b] != curd)
                curd = bdepth[b]
            ni, no = ins | {src}, outs | {b}
            nr = rec + nfan.get(b, 1)
            cost = sum(regcost(F, x) for x in ni) + sum(regcost(F, x) for x in no)
            if cur and (split or cost > rlim or nr > clim):
                outl.append((cur, ins, outs))
                cur, ins, outs, rec, made = [], set(), set(), 0, set()
                ni, no, nr = {src}, {b}, nfan.get(b, 1)
            cur.append(t[0][0]); ins, outs, rec = ni, no, nr; made.add(b)
        if cur: outl.append((cur, ins, outs))
        return [[nl, sorted(i), sorted(o), set(), {}] for nl, i, o in outl]

    out = list(pack(insert.get(-1, [])))
    for i, t in enumerate(tasks):
        out.append(t)
        if i in insert: out.extend(pack(insert[i]))
    return out

def _strip_outer(e):
    """inner text of `( ... )` -- only when the FIRST paren matches the LAST.
    `(uint8_t)(x) & (uint8_t)(y)` also starts with '(' and ends with ')', and
    blindly stripping them produced unbalanced garbage."""
    if not (e.startswith('(') and e.endswith(')')): return None
    d = 0
    for i, ch in enumerate(e):
        if ch == '(': d += 1
        elif ch == ')':
            d -= 1
            if d == 0: return e[1:-1] if i == len(e) - 1 else None
    return None


def _top_split(e):
    """split a fully-parenthesised `(A op B)` at its top-level operator"""
    inner = _strip_outer(e)
    if inner is None: return None
    d = 0
    for i, ch in enumerate(inner):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif (d == 0 and ch in '|&^+' and 0 < i < len(inner) - 1
              and inner[i - 1] == ' ' and inner[i + 1] == ' '
              and inner[i + 1] != ch and inner[i - 1] != ch):
            return inner[:i - 1], ch, inner[i + 2:]
        elif (d == 0 and inner[i:i + 2] in ('&&', '||')
              and 0 < i < len(inner) - 3
              and inner[i - 1] == ' ' and inner[i + 2] == ' '):
            # BOOM's ROB builds long `a && b && c ...` exception predicates.
            # Both operands are boolean, so a temporary at the statement's width
            # holds them exactly -- unlike the comparison operators, whose
            # operands are WIDER than their result.
            return inner[:i - 1], inner[i:i + 2], inner[i + 3:]
    return None


def _top_ternary(e):
    """split a fully-parenthesised `(C ? V : Z)` -> (C, V, Z), else None"""
    inner = _strip_outer(e)
    if inner is None: return None
    d, q, c = 0, None, None
    for i, ch in enumerate(inner):
        if ch in '([': d += 1
        elif ch in ')]': d -= 1
        elif d == 0 and inner[i:i + 3] == ' ? ':
            if q is not None: return None
            q = i
        elif d == 0 and inner[i:i + 3] == ' : ':
            if c is not None: return None
            c = i
    if q is None or c is None or c < q: return None
    return inner[:q], inner[q + 3:c], inner[c + 3:]


def _is_operand(s):
    """one operand: no space outside parentheses (the emitter parenthesises every
    binary operator, so `(uint8_t)(x)`, `vshr(a, 3)`, `0x1u` and `(a & b)` pass)"""
    d = 0
    for ch in s:
        if ch in '([': d += 1
        elif ch in ')]': d -= 1
        elif ch == ' ' and d == 0: return False
    return d == 0 and bool(s)


def gen_tree(F, mode='1', min_len=4):
    """GENTREE: rebuild linear chains as balanced trees.

    Chisel lowers a dynamic Vec read `v(idx)` and every `when` inside a loop to a
    priority-mux chain, one net per entry:
        _GEN_k = (C_k ? V_k : _GEN_(k-1))
    and the emitter turns many of them into OR / AND chains (`c_k | _GEN_(k-1)`).
    Bit-slicing builds the same chain inside ONE expression (a variable shift
    word = nested ternaries).  Each link is a dependence, so a chain of m entries
    is m deep.  This pass rewrites it to depth O(log m):

      mux    first-true-wins over [(C1,V1) .. (Cm,Vm)] else B
             = any(C1..Cj) ? first-true(C1..Cj) : first-true(Cj+1..Cm else B)
      assoc  a | b | c | ...  (also & and ^) of same-width links -> a balanced tree

    A link P is absorbed only if it has ONE reader (the next link), a single full
    assignment and the head's width, so nothing else can observe the removed nets.
    mode: '1'/'all' both, 'mux' only priority muxes, 'assoc' only | & ^ chains.
    """
    do_mux = mode in ('1', 'all', 'mux')
    do_assoc = mode in ('1', 'all', 'assoc')
    known = set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems}
    readers = collections.Counter()
    for k, ds in F.deps.items():
        for d in ds: readers[d] += 1
    for k, ds in F.regdeps.items():
        for d in ds: readers[d] += 1
    topout = {n for n, _ in F.top_out}

    def single(n):
        al = F.assigns.get(n)
        if not al or len(al) != 1 or al[0][0] is not None or al[0][1] is not None:
            return None
        return al[0][3]

    def absorbable(p, w, absorbed):
        return (p in F.assigns and p not in absorbed and p not in topout
                and p not in F.regs and p not in F.mems and readers[p] == 1
                and F.width.get(p) == w and single(p) is not None)

    def refs(e):
        return {t for t in _IDENT.findall(e) if t in known}

    def same_op(e, op):
        s = _top_split(e) if e and e.startswith('(') else None
        return bool(s) and s[1] == op

    # A net that is itself a link of a longer chain is rebuilt as part of that
    # chain's head, never as a head of its own (that would only nest trees).
    linked = set()
    for n in F.assigns:
        r, w = single(n), F.width.get(n)
        if r is None or w is None: continue
        if do_mux and _top_ternary(r):
            t = _top_ternary(r)
            while t:
                z = t[2].strip()
                if _IDENT_ONLY.match(z):
                    if absorbable(z, w, ()) and _top_ternary(single(z)): linked.add(z)
                    break
                t = _top_ternary(z) if z.startswith('(') else None
        if do_assoc:
            sp = _top_split(r) if r.startswith('(') else None
            if sp and sp[1] in ('|', '&', '^'):
                op, stack = sp[1], [r]
                while stack:
                    e = stack.pop().strip()
                    s = _top_split(e) if e.startswith('(') else None
                    if s and s[1] == op: stack += [s[0], s[2]]; continue
                    if _IDENT_ONLY.match(e) and absorbable(e, w, ()) and same_op(single(e), op):
                        linked.add(e)

    stats = collections.Counter()
    heads = sorted(F.assigns)
    absorbed_all = set()

    for head in heads:
        if head in absorbed_all or head in linked or head in F.regs or head in F.mems: continue
        rhs = single(head)
        if rhs is None: continue
        w = F.width.get(head)
        if w is None or w > 64: continue
        absorbed = set()
        made = []                                   # (name, width, expr)
        cnt = [0]

        def mat(expr, tw):
            if _IDENT_ONLY.match(expr) or not ('(' in expr or ' ' in expr): return expr
            t = f"{head}__gt{cnt[0]}"; cnt[0] += 1
            made.append((t, tw, expr)); return t

        new = None
        # ---- priority-mux chain ------------------------------------------
        if do_mux and _top_ternary(rhs):
            items, cur, base = [], rhs, None
            while True:
                t = _top_ternary(cur)
                if t is None: base = cur; break
                c, v, z = t
                items.append((c, v))
                z = z.strip()
                if _IDENT_ONLY.match(z) and absorbable(z, w, absorbed) and _top_ternary(single(z)):
                    absorbed.add(z); cur = single(z); continue
                if z.startswith('(') and _top_ternary(z):
                    cur = z; continue
                base = z; break
            if len(items) >= min_len and base is not None:
                def anyc(cs):
                    cs = [f"(({c}) ? 1u : 0u)" for c in cs]
                    while len(cs) > 1:
                        cs = [mat(f"({cs[i]} | {cs[i + 1]})", 1) if i + 1 < len(cs) else cs[i]
                              for i in range(0, len(cs), 2)]
                    return cs[0]
                def build(its, b):
                    if len(its) <= 2:
                        e = b
                        for c, v in reversed(its): e = f"({c} ? {v} : {e})"
                        return e
                    j = len(its) // 2
                    hi, lo = its[:j], its[j:]
                    sel = anyc([c for c, _ in hi])
                    eh = mat(build(hi[:-1], hi[-1][1]), w)
                    el = mat(build(lo, b), w)
                    return f"({sel} ? {eh} : {el})"
                new = build(items, base)
                stats['mux chains'] += 1; stats['mux links'] += len(items)
            else:
                # nothing rebuilt: the links collected above stay in place
                absorbed = set(); made.clear(); cnt[0] = 0
        # ---- associative chain (| & ^) ------------------------------------
        if new is None and do_assoc:
            sp = _top_split(rhs)
            if sp and sp[1] in ('|', '&', '^'):
                op = sp[1]; leaves = []; ok = True
                stack = [rhs]
                while stack:
                    e = stack.pop().strip()
                    s = _top_split(e) if e.startswith('(') else None
                    if s and s[1] == op:
                        stack.append(s[2]); stack.append(s[0]); continue
                    if (_IDENT_ONLY.match(e) and absorbable(e, w, absorbed)
                            and same_op(single(e), op)):
                        absorbed.add(e); stack.append(single(e)); continue
                    if not _is_operand(e): ok = False; break
                    leaves.append(e)
                if ok and len(leaves) >= min_len and absorbed:
                    while len(leaves) > 2:
                        leaves = [mat(f"({leaves[i]} {op} {leaves[i + 1]})", w) if i + 1 < len(leaves) else leaves[i]
                                  for i in range(0, len(leaves), 2)]
                    new = f"({leaves[0]} {op} {leaves[1]})"
                    stats['assoc chains'] += 1; stats['assoc links'] += len(leaves)
                elif not ok:
                    absorbed = set()
        if new is None:
            continue
        # nothing in the rebuilt logic may read a net this rewrite removes
        allrefs = refs(new)
        for _t, _tw, _e in made: allrefs |= refs(_e)
        if allrefs & absorbed:
            stats['skipped (self-reference)'] += 1; continue
        for t, tw, e in made:
            known.add(t); F.width[t] = tw
            F.assigns[t] = [(None, None, tw, e)]
            F.deps[t] = refs(e)
        F.assigns[head] = [(None, None, w, new)]
        F.deps[head] = refs(new) - {head}
        for p in absorbed:
            del F.assigns[p]; F.deps.pop(p, None); F.width.pop(p, None)
        absorbed_all |= absorbed
        stats['nets added'] += len(made); stats['nets removed'] += len(absorbed)
    return dict(stats)


def _shift_split(e):
    """split `(A >> B)` / `(A << B)` at the shift.

    BOOM's I$ reads a 32-way way-select mux and then shifts it, so the whole
    chain hangs under a `>>` that _top_split cannot see (it only matches the
    single-character operators | & ^ +).  Only the LEFT operand is safe to name
    as a temporary: a shift preserves its width, whereas the shift amount may be
    narrower than the result and the comparison operators have operands WIDER
    than their 1-bit result, which a same-width temporary would truncate.
    """
    inner = _strip_outer(e)
    if inner is None: return None
    d = 0
    for i, ch in enumerate(inner):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif (d == 0 and inner[i:i + 2] in ('>>', '<<')
              and 0 < i < len(inner) - 3
              and inner[i - 1] == ' ' and inner[i + 2] == ' '):
            return inner[:i - 1], inner[i:i + 2], inner[i + 3:]
    return None


# W<N> is std::array<uint32_t, N>, so a template parameter is a WORD count.
# wtrim/wshl/wshr/wshrs are W<N> -> W<N>; only wresize/wsextend/wfromu change
# width, and those carry the result width in the template parameter.
_WIDE_KEEP = ('wor', 'wand', 'wxor', 'wadd', 'wsub', 'wshl', 'wshr', 'wshrs', 'wtrim')
_WIDE_SET  = re.compile(r'^(wresize|wsextend|wfromu)<(\d+)')


_WW_MEMO = {}


def _wide_width(e, default=None):
    """Exact bit width of a wide-helper expression, or `default`.

    Needed because a temporary must be declared at the width of the
    sub-expression it holds: naming `wor(...)` inside `wresize<36>(...)` with the
    outer width would declare W<36> and assign it a W<9>, which does not compile.

    NOTE(claude): memoised.  This is a pure function of (text, default) -- it
    only inspects the expression string -- but it recurses into BOTH arms of a
    ternary and into arg 0 of every width-preserving call, and since
    `split_wide_exprs.temp()` started consulting it on every hoist, the same
    sub-expressions were re-walked once per enclosing level.  On gemmini-64 that
    turned the pass into the dominant cost (py-spy showed 14 nested
    `_wide_width` frames under `temp`/`rec` after 1h39m).  Results are
    unchanged; only the repeated work goes away.
    """
    e = e.strip()
    _k = (e, default)
    _hit = _WW_MEMO.get(_k, _MISS)
    if _hit is not _MISS: return _hit
    _r = _wide_width_uncached(e, default)
    _WW_MEMO[_k] = _r
    return _r


_MISS = object()


def _wide_width_uncached(e, default=None):
    m = _WIDE_SET.match(e)
    if m: return int(m.group(2)) * 32
    # NOTE(claude): a brace aggregate carries its word count in the template
    # parameter.  Without this the width-preserving recursion below bottoms out
    # on `W<7>{...}` and returns the caller's default -- the STATEMENT's width --
    # so `wor(wshl(W<7>{...}, 16, 224), ...)` inside a 256-bit statement was
    # parked in a W<8> temporary and did not compile.
    m = re.match(r'W<(\d+)>\{', e)
    if m and e.endswith('}'): return int(m.group(1)) * 32
    # NOTE(claude): `wamt()` NARROWS a wide shift amount to a uint32_t, so the
    # text under it says nothing about the result.  Reporting the enclosing
    # statement's width here parked `wamt(<4351-bit expr>)` in a W<136>
    # temporary (4 of radiance's remaining tasks).
    if e.startswith('wamt('): return 32
    for f in _WIDE_KEEP:                       # width-preserving: ask arg 0
        if e.startswith(f + '(') or e.startswith(f + '<'):
            cs = _call_split(e)
            if cs and cs[1]: return _wide_width(cs[1][0], default)
            return default
    # NOTE(claude): a ternary is as wide as its ARMS, which is not the
    # statement's width when the statement widens the result afterwards:
    # `wresize<8>(c ? A : B)` over W<7> arms declared a W<8> temporary holding
    # a W<7> value.  Either arm answers; a ternary whose arms disagree would
    # not have compiled before this either.
    tr = _ternary_split(e)
    if tr is not None:
        _c, _a, _b = tr
        wa = _wide_width(_a)
        if wa is not None: return wa
        wb = _wide_width(_b)
        if wb is not None: return wb
    return default


def _call_split(e):
    """split `wor(A, B)` -- wide operators are emitted as calls, not infix,
    so neither the infix nor the ternary splitter could see inside them"""
    for f in _WIDE_KEEP:
        pre = None
        if e.startswith(f + '(') and e.endswith(')'):
            pre = f + '('
        elif e.startswith(f + '<') and e.endswith(')'):
            k = e.find('>(')
            if k > 0: pre = e[:k + 2]
        if pre:
            inner, d, parts, last = e[len(pre):-1], 0, [], 0
            for i, ch in enumerate(inner):
                # brace depth matters too: `wand(a, W<16>{x, y, ...})` was being
                # cut at the commas INSIDE the aggregate, yielding 17 bogus parts
                # instead of 2, so the aggregate never reached _agg_split.
                if ch in '({': d += 1
                elif ch in ')}': d -= 1
                elif ch == ',' and d == 0:
                    parts.append(inner[last:i]); last = i + 2
            parts.append(inner[last:])
            if len(parts) >= 2:
                return pre[:-1], parts
    return None


def _agg_split(e):
    """Split `W<N>{a0, a1, ... aN-1}` into low and high halves.

    A brace initialiser reads every word at once, so an 18-word aggregate is 18
    registers and no other rule can cut it.  The halves recombine exactly:
    W<N>{lo..hi} == wor(wresize<N>(W<K>{lo}), wshl(wresize<N>(W<N-K>{hi}), K*32, N*32))
    -- low words keep their position, high words shift up by K*32 bits.
    Returns (K, lo_expr, hi_expr, N) or None.
    """
    m = re.fullmatch(r'W<(\d+)>\{(.*)\}', e.strip(), re.S)
    if not m: return None
    n = int(m.group(1))
    parts, d, last = [], 0, 0
    inner = m.group(2)
    for i, ch in enumerate(inner):
        if ch in '(<{': d += 1
        elif ch in ')>}': d -= 1
        elif ch == ',' and d == 0:
            parts.append(inner[last:i].strip()); last = i + 1
    parts.append(inner[last:].strip())
    if len(parts) != n or n < 4: return None
    k = n // 2
    return k, f"W<{k}>{{{', '.join(parts[:k])}}}", f"W<{n-k}>{{{', '.join(parts[k:])}}}", n


def _cast_split(e):
    """split `wresize<N>(X)` / `wsextend<N,M>(X, ...)` -- the width-CHANGING
    helpers.  They take a single value argument, so the chain can be cut there
    as long as the temporary is declared at X's own width (which _wide_width
    computes exactly from the template parameters underneath).  Returns
    (prefix, X, trailing-args) or None."""
    for f in ('wresize', 'wsextend'):
        if e.startswith(f + '<') and e.endswith(')'):
            k = e.find('>(')
            if k < 0: continue
            inner, d, parts, last = e[k + 2:-1], 0, [], 0
            for i, ch in enumerate(inner):
                if ch == '(': d += 1
                elif ch == ')': d -= 1
                elif ch == ',' and d == 0:
                    parts.append(inner[last:i]); last = i + 2
            parts.append(inner[last:])
            if parts and parts[0].strip():
                return e[:k + 2], parts[0], parts[1:]
    return None


# NOTE(claude): ---------------- C-type inference over emitted text -----------
# The splitter hoists a sub-expression into a named temporary, and a temporary
# is only value-preserving when it is declared with the SAME C TYPE as the
# sub-expression it replaces.  Guessing a width truncates 64-bit intermediates
# inside a 32-bit statement; declaring everything 64-bit wastes a register per
# temporary.  Neither is necessary: the generated text is a small, regular C
# subset, so the exact C type can be RECOVERED from it.  That is what these
# helpers do -- and they answer "I don't know" (None) rather than guess, so an
# un-typable sub-expression is simply never hoisted.
#
# Types are modelled as:
#   'u8' 'u16' 'u32' 'u64'   uint8_t / uint16_t / uint32_t / unsigned long long
#   'i32'                     int -- an INTEGER PROMOTION result, or a bool
#   'wN'                      W<N>
# Everything EXCEPT 'i32' (and None) is hoistable: a Lotus edge reproduces that
# C type exactly, so naming the sub-expression is a pure renaming -- identical
# type, identical value, and the enclosing operator promotes the temporary the
# same way it promoted the original text.  'i32' is refused because it is
# SIGNED and may be negative (`(~(uint8_t)x)` is), and parking a negative int
# in an unsigned edge would change what a later `>>` or `<` does.
_CSCALARS = ('unsigned long long', 'uint32_t', 'uint16_t', 'uint8_t')
_CAST_HEAD = re.compile(r'\((unsigned long long|uint32_t|uint16_t|uint8_t)\)(.*)$', re.S)
_CTY_OF = {'uint8_t': 'u8', 'uint16_t': 'u16', 'uint32_t': 'u32',
           'unsigned long long': 'u64'}
_IDENT_ONLY = re.compile(r'[A-Za-z_]\w*$')
_HEX_LIT = re.compile(r'0[xX][0-9a-fA-F]+(u|ull|ll|)$')
# NOTE(claude): the emitter also prints DECIMAL literals -- the bit-slicer seeds
# every carry chain with `+ 0ull` and shift amounts are printed bare.  Without
# this `_expr_ty` answered None for them, which made the whole enclosing sum
# un-typable and therefore un-hoistable: radiance's gemmini address adder stayed
# one task of 15 registers against a cap of 14.
_DEC_LIT = re.compile(r'(\d+)(ull|llu|ll|u|)$')
_ARRSEL = re.compile(r'([A-Za-z_]\w*)\[(.*)\]$', re.S)
_TMPL_CALL = re.compile(r'([A-Za-z_]\w*)\s*(<[^()]*>)?\(')

# wide helpers whose result type is the type of argument 0
_W_ARG0 = ('wor', 'wand', 'wxor', 'wadd', 'wsub', 'wshl', 'wshr', 'wshrs',
           'wtrim', 'wnot')
_W_BOOL = ('weq', 'wlt', 'wlts', 'wredor', 'wredand')


def _w2ty(w):
    return ('u8' if w <= 8 else 'u16' if w <= 16 else 'u32' if w <= 32
            else 'u64' if w <= 64 else 'w%d' % nwords(w))


def _peel(e):
    """strip every layer of redundant outer parentheses"""
    e = e.strip()
    while True:
        i = _strip_outer(e)
        if i is None: return e
        e = i.strip()


def _peel1(e):
    """strip redundant outer parentheses but KEEP the innermost pair.

    `_top_split`/`_shift_split`/`_ternary_split` all begin with `_strip_outer`,
    so they need exactly one layer left; peeling all the way (`((A | B))` ->
    `A | B`) made every one of them fail.
    """
    e = e.strip()
    while True:
        i = _strip_outer(e)
        if i is None: return e
        i = i.strip()
        if _strip_outer(i) is None: return e
        e = i


def _scan_top(e, ops):
    """(index, op) of the LAST top-level occurrence of any of `ops`, or None.

    Every binary operator the emitter prints is surrounded by single spaces,
    while template brackets (`W<3>`, `wresize<4>(`) and casts never are, so
    requiring the spaces is what keeps `<`/`>` unambiguous.  The LAST match is
    the right split point for the left-associative operators.
    """
    d, best = 0, None
    i, n = 0, len(e)
    while i < n:
        ch = e[i]
        if ch in '([{': d += 1
        elif ch in ')]}': d -= 1
        elif d == 0 and ch == ' ':
            for op in ops:
                if e.startswith(' ' + op + ' ', i):
                    best = (i + 1, op); i += len(op); break
        i += 1
    return best


def _first_top(e, ch, start=0):
    """index of the FIRST top-level ` ch ` (space-delimited), or -1"""
    d = 0
    for i in range(len(e)):
        c = e[i]
        if c in '([{': d += 1
        elif c in ')]}': d -= 1
        elif (d == 0 and i >= start and c == ch and i and e[i-1] == ' '
              and i + 1 < len(e) and e[i+1] == ' '):
            return i
    return -1


def _promote(t):
    return 'i32' if t in ('u8', 'u16') else t


def _conv(a, b):
    """usual arithmetic conversions on two modelled types"""
    if a is None or b is None: return None
    if a.startswith('w') or b.startswith('w'): return None
    a, b = _promote(a), _promote(b)
    if 'u64' in (a, b): return 'u64'
    if 'u32' in (a, b): return 'u32'
    return 'i32'


def _args_of(inner):
    """split a call's argument list on top-level commas"""
    parts, d, last = [], 0, 0
    for i, ch in enumerate(inner):
        if ch in '([{': d += 1
        elif ch in ')]}': d -= 1
        # `<`/`>` nest only as TEMPLATE brackets (`W<3>`, `wresize<2>(`), which
        # are never space-delimited -- a space-delimited one is a comparison.
        elif ch == '<' and i and inner[i-1] not in ' ,(' and inner[i+1:i+2] != ' ': d += 1
        elif ch == '>' and i and inner[i-1] != ' ': d -= 1
        elif ch == ',' and d == 0:
            parts.append(inner[last:i]); last = i + 1
    parts.append(inner[last:])
    return [p.strip() for p in parts]


def _expr_ty(e, F, d=0):
    """modelled C type of an emitted expression, or None when unknown"""
    if d > 100: return None
    e = _peel(e)
    if not e: return None

    q = _first_top(e, '?')                  # C ? A : B
    if q >= 0:
        c = _first_top(e, ':', q + 1)
        if c < 0: return None
        return _conv(_expr_ty(e[q+2:c-1], F, d+1), _expr_ty(e[c+2:], F, d+1))

    for ops in (('||',), ('&&',), ('==', '!='), ('<=', '>=', '<', '>')):
        if _scan_top(e, ops) is not None: return 'i32'   # a C bool is an int
    for ops in (('|',), ('^',), ('&',), ('+', '-'), ('*', '/', '%')):
        t = _scan_top(e, ops)
        if t is not None:
            i, op = t
            return _conv(_expr_ty(e[:i-1], F, d+1), _expr_ty(e[i+len(op)+1:], F, d+1))
    t = _scan_top(e, ('<<', '>>'))
    if t is not None:                       # a shift keeps its promoted lhs
        return _promote(_expr_ty(e[:t[0]-1], F, d+1))

    if e[0] == '!':                         # a logical negation is an int 0/1
        return 'i32'
    if e[0] in '~-':                        # unary: promotes its operand
        return _promote(_expr_ty(e[1:], F, d+1))

    m = _CAST_HEAD.match(e)                 # a cast binds tighter than any op
    if m and m.group(2).strip():
        return _CTY_OF[m.group(1)]

    if _IDENT_ONLY.match(e):
        b = e[:-len(QS)] if (e.endswith(QS) or e.endswith(DS)) else None
        if b is not None and b in F.mems: return None      # a whole memory
        w = F.width.get(e, F.width.get(b))
        return None if w is None else _w2ty(w)
    if _HEX_LIT.match(e):
        return 'u64' if e.lower().endswith('ll') else 'u32'
    m = _DEC_LIT.match(e)
    if m:
        sfx = m.group(2).lower()
        # an UNSUFFIXED decimal is a signed `int`, which is exactly the type
        # `_hoist_width` refuses, so report it as such rather than guessing.
        return ('u64' if sfx in ('ull', 'llu') else 'u32' if sfx == 'u'
                else None if sfx == 'll' else 'i32')

    m = re.match(r'W<(\d+)>\{', e)
    if m and e.endswith('}'): return 'w' + m.group(1)

    m = _ARRSEL.match(e)                    # memory element
    if m:
        b = m.group(1)
        base = b[:-len(QS)] if (b.endswith(QS) or b.endswith(DS)) else b
        if base in F.mems:
            return _w2ty(F.mems[base][0])
        return None

    m = _TMPL_CALL.match(e)
    if m and e.endswith(')'):
        fn, tmpl = m.group(1), m.group(2) or ''
        args = _args_of(e[m.end():-1])
        tp = re.findall(r'\d+', tmpl)
        if fn in ('wresize', 'wfromu', 'wsextend') and tp: return 'w' + tp[0]
        if fn in _W_ARG0 and args: return _expr_ty(args[0], F, d + 1)
        if fn in _W_BOOL: return 'i32'
        if fn == 'wsel64': return 'u64'
        if fn == 'wamt': return 'u32'    # NOTE(claude): narrows a wide shift amount
        if fn in ('vshl', 'vshr') and args: return _expr_ty(args[0], F, d + 1)
        if fn == 'vshrs' and args: return _expr_ty(args[0], F, d + 1)
        if fn == 'vsext': return None                 # signed: never hoistable
        if fn.startswith('__builtin_'): return 'i32'
    return None


# NOTE(claude): ------------- VALUE-width analysis (not C type) -------------
# An OR of 1-bit nets has C type `int` because of integer promotion, so the
# type analysis above refuses to name it -- yet its VALUE never exceeds one
# bit.  Radiance's L2 scheduler builds 43-way reductions of exactly that shape
# (85 operands in one node), so refusing them left the worst tasks untouched.
# This bounds the significant bits of the value instead; when the bound is 16
# or less the sub-expression is parked in a uint16_t, which promotes back to
# the IDENTICAL int at the point of use.  Anything that can go negative
# (`~x`, `-x`, a plain `a - b` on promoted operands) yields None.
_HEXV = re.compile(r'0[xX]([0-9a-fA-F]+)(?:u|ull|ll)?$')
_DECV = re.compile(r'(\d+)(?:ull|llu|ll|u|)$')
_CAST_BITS = {'uint8_t': 8, 'uint16_t': 16, 'uint32_t': 32,
              'unsigned long long': 64}


def _const_int(e):
    e = _peel(e)
    m = _HEXV.match(e)
    if m: return int(m.group(1), 16)
    m = _DECV.match(e)
    return int(m.group(1)) if m else None


def _val_width(e, F, d=0):
    """upper bound on the significant bits of the value, or None if unknown"""
    if d > 100: return None
    e = _peel(e)
    if not e: return None

    q = _first_top(e, '?')
    if q >= 0:
        c = _first_top(e, ':', q + 1)
        if c < 0: return None
        a = _val_width(e[q+2:c-1], F, d+1); b = _val_width(e[c+2:], F, d+1)
        return None if (a is None or b is None) else max(a, b)
    for ops in (('||',), ('&&',), ('==', '!='), ('<=', '>=', '<', '>')):
        if _scan_top(e, ops) is not None: return 1
    for ops in (('|',), ('^',), ('&',)):
        t = _scan_top(e, ops)
        if t is not None:
            i, op = t
            a = _val_width(e[:i-1], F, d+1); b = _val_width(e[i+2:], F, d+1)
            if op == '&':      # a mask bounds the result on its own
                if a is None: return b
                return a if b is None else min(a, b)
            return None if (a is None or b is None) else max(a, b)
    t = _scan_top(e, ('<<', '>>'))
    if t is not None:
        i, op = t
        a = _val_width(e[:i-1], F, d+1)
        if a is None: return None
        if op == '>>': return a
        k = _const_int(e[i+3:])
        return None if k is None else a + k
    t = _scan_top(e, ('+', '-'))
    if t is not None:
        i, op = t
        if op == '-': return None               # may go negative as an int
        a = _val_width(e[:i-1], F, d+1); b = _val_width(e[i+2:], F, d+1)
        return None if (a is None or b is None) else max(a, b) + 1
    t = _scan_top(e, ('*', '/', '%'))
    if t is not None:
        i, op = t
        a = _val_width(e[:i-1], F, d+1); b = _val_width(e[i+2:], F, d+1)
        if op == '*': return None if (a is None or b is None) else a + b
        return a if op == '/' else b            # x % m is bounded by m

    if e[0] == '!' and e[1:2] != '=': return 1
    if e[0] in '~-': return None                # a negative int
    m = _CAST_HEAD.match(e)
    if m and m.group(2).strip():
        bits = _CAST_BITS[m.group(1)]
        a = _val_width(m.group(2), F, d + 1)
        return bits if a is None else min(a, bits)
    if _IDENT_ONLY.match(e):
        b = e[:-len(QS)] if (e.endswith(QS) or e.endswith(DS)) else None
        if b is not None and b in F.mems: return None
        return F.width.get(e, F.width.get(b))
    m = _HEXV.match(e)
    if m: return max(1, int(m.group(1), 16).bit_length())
    m = _DECV.match(e)
    if m: return max(1, int(m.group(1)).bit_length())
    m = _ARRSEL.match(e)
    if m:
        b = m.group(1)
        base = b[:-len(QS)] if (b.endswith(QS) or b.endswith(DS)) else b
        return F.mems[base][0] if base in F.mems else None
    m = _TMPL_CALL.match(e)
    if m and e.endswith(')'):
        fn, args = m.group(1), _args_of(e[m.end():-1])
        if fn in _BOOL_CALLS: return 1
        if fn == 'vshr' and args: return _val_width(args[0], F, d + 1)
        if fn == 'vshl' and len(args) >= 2:
            a, k = _val_width(args[0], F, d + 1), _const_int(args[1])
            return None if (a is None or k is None) else a + k
        if fn == 'wsel64' and len(args) >= 3: return _const_int(args[2])
        if fn == 'wamt': return 32
    return None


_BOOL_CALLS = _W_BOOL + ('__builtin_parityll',)


def _bool_valued(e):
    """True when the expression can only ever evaluate to 0 or 1.

    Such a value fits a 1-bit Lotus edge EXACTLY even though its C type is
    `int`, and a uint8_t holding 0/1 promotes back to the identical int -- so
    these are hoistable although `_expr_ty` reports the unhoistable `i32`.
    """
    e = _peel(e)
    if not e: return False
    for ops in (('||',), ('&&',), ('==', '!='), ('<=', '>=', '<', '>')):
        if _scan_top(e, ops) is not None: return True
    if _scan_top(e, ('|',)) or _scan_top(e, ('^',)) or _scan_top(e, ('&',)):
        return False
    if e[0] == '!' and e[1:2] != '=': return True
    m = re.match(r'([A-Za-z_]\w*)\s*(<[^()]*>)?\(', e)
    return bool(m and e.endswith(')') and m.group(1) in _BOOL_CALLS)


def _hoist_width(e, F):
    """bit width to declare a temporary holding `e`, or None if not hoistable.

    Every modelled type but `int` qualifies, because a Lotus edge reproduces it
    exactly.  `int` is refused -- `(~(uint8_t)x)` has type int and a NEGATIVE
    value, and parking that in an unsigned edge would change what a later `>>`
    or `<` does -- unless the expression is provably 0/1, which fits a 1-bit
    edge and promotes back to the identical int.
    """
    t = _expr_ty(e, F)
    if t == 'i32':
        if _bool_valued(e): return 1
        # a narrow `int`: hoistable at 16 bits, which promotes back identically
        vw = _val_width(e, F)
        return 16 if (vw is not None and vw <= 16) else None
    if t == 'u8': return 8
    if t == 'u16': return 16
    if t == 'u32': return 32
    if t == 'u64': return 64
    if t and t.startswith('w'):
        try: return 32 * int(t[1:])
        except ValueError: return None
    return None


def _anycall_split(e):
    """any `f(...)` / `f<T...>(...)` whose closing paren ends the text.

    `_call_split` only knows the width-preserving wide operators and
    `_cast_split` only `wresize`/`wsextend`, so e.g. `wsel64(W<8>{...}, lsb, w)`
    -- an eight-word operand, eight registers -- matched nothing.  Returns
    (prefix-without-paren, [args]) or None.
    """
    e = _peel(e)
    m = re.match(r'([A-Za-z_]\w*)\s*(<[^()]*>)?\(', e)
    if not m or not e.endswith(')'): return None
    # the opening paren must be closed by the FINAL character, or this is not
    # one call but something like `f(a) | g(b)`
    d = 0
    for i in range(m.end() - 1, len(e)):
        if e[i] == '(': d += 1
        elif e[i] == ')':
            d -= 1
            if d == 0: return (None if i != len(e) - 1
                               else (e[:m.end() - 1], _args_of(e[m.end():-1])))
    return None


def _unary_split(e):
    """`!X` / `~X` / `-X` -- returns (op, X) or None.

    Radiance's lane masks are `(~(uint8_t)(<7-way OR>))` per bit: the OR chain
    hangs under a unary operator that no rule could see past, and the operator's
    own result is a (possibly negative) int, so only the OPERAND is nameable.
    """
    e = _peel(e)
    if e[:1] in ('!', '~', '-') and e[1:2] not in ('', '='):
        return e[0], e[1:].strip()
    return None


_INFIX_PREC = (('||',), ('&&',), ('|',), ('^',), ('&',), ('==', '!='),
               ('<=', '>=', '<', '>'), ('<<', '>>'), ('+', '-'),
               ('*', '/', '%'))


def _typed_infix_split(e):
    """split `(A op B)` at its LOWEST-precedence top-level operator, for ANY
    operator -- comparisons and shifts included.

    `_top_split` deliberately refuses these because an operand of `<`/`!=` is
    WIDER than the 1-bit result, so a temporary at the statement's width would
    truncate it.  With `_hoist_width` the operand's own C type is known exactly,
    which removes that objection.  Returns (A, op, B) or None.

    Unlike `_top_split` this does not insist on a surrounding pair of
    parentheses: `replicate` emits `(a | b | c)` with SEVERAL top-level
    operators, and after one cut the remainder `b | c` has none left.
    """
    inner = _peel(e)
    if not inner: return None
    for ops in _INFIX_PREC:
        t = _scan_top(inner, ops)
        if t is not None:
            i, op = t
            return inner[:i - 1], op, inner[i + len(op) + 1:]
    return None


def _cast_chain(rest):
    """NOTE(claude): True when `rest` is the whole operand of the cast in front
    of it -- a balanced group, a bare name, or ANOTHER cast applied to one of
    those.  The single-cast test this replaces refused `(unsigned long long)
    (uint32_t)(<chain>)`, which is how radiance's gemmini address arithmetic
    nests its 64-bit intermediates: no rule could see under the outer cast, so
    a 10-input node stayed one task of 16 registers against a cap of 14.
    `(uint32_t)a << 3` is still refused -- a cast binds tighter than any
    operator, so the text after it is NOT the cast's operand there.
    """
    while True:
        if _strip_outer(rest) is not None or _IDENT_ONLY.match(rest): return True
        m = _CAST_HEAD.match(rest)
        if not m: return False
        rest = m.group(2).strip()
        if not rest: return False


def _plaincast_split(e):
    """`(T)X` with a plain C scalar cast at the top -- returns (T, X) or None.

    The 32-way lane masks that blow the register budget are concat chains
    wrapped in exactly this, e.g. `(unsigned long long)((a << 14) | (...))`.
    `_cast_split` only knows the WIDE helpers, and `_strip_outer` refuses the
    text because its first `(` closes after the type name, so no existing rule
    could see past the cast and the whole chain stayed in one task.  X must be
    the entire remainder (a balanced group or a bare name): a cast binds
    tighter than any operator, so `(uint32_t)a << 3` must NOT be cut here.
    """
    # `((unsigned long long)(...))` -- a FULL peel here, because _peel1 keeps a
    # layer that would hide the cast (the cast's own `(` is not the outer one).
    m = _CAST_HEAD.match(_peel(e))
    if not m: return None
    rest = m.group(2).strip()
    if not rest: return None
    if not _cast_chain(rest): return None
    return m.group(1), rest


def _ternary_split(e):
    """split `(C ? A : B)` at its top level"""
    inner = _strip_outer(e)
    if inner is None: return None
    d, q, c = 0, -1, -1
    for i, ch in enumerate(inner):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif d == 0 and ch == '?' and q < 0 and i and inner[i-1] == ' ': q = i
        elif d == 0 and ch == ':' and q >= 0 and c < 0 and inner[i-1] == ' ': c = i
    if q < 0 or c < 0: return None
    return inner[:q-1], inner[q+2:c-1], inner[c+2:]


_AGG = re.compile(r'W<(\d+)>\{([^{}]*)\}')


def fold_word_aggregates(F):
    """Give `W<N>{x__w0, ... x__wN-1}` a single named definition.

    The bit-slicer splits a wide value into 32-bit words, but a consumer that
    wants the whole value re-assembles it with a brace initialiser listing every
    word.  Each word is a separate argument, so BOOM's branch predictor produced
    single-statement tasks reading 18 nets -- while the original wide net still
    exists and costs ONE register when passed PARTIAL.  Folding the aggregate
    back is exact: same bits, same order.
    """
    n = [0]

    def fold(e):
        if not isinstance(e, str) or 'W<' not in e: return e
        def sub(m):
            cnt = int(m.group(1))
            parts = [x.strip() for x in m.group(2).split(',')]
            if len(parts) != cnt or cnt < 2: return m.group(0)
            base = None
            for i, x in enumerate(parts):
                mm = re.fullmatch(r'(\w+)__w(\d+)', x)
                if not mm or int(mm.group(2)) != i: return m.group(0)
                if base is None: base = mm.group(1)
                elif base != mm.group(1): return m.group(0)
            if F.width.get(base) != cnt * 32: return m.group(0)
            # Do NOT fold to `base` itself: the slicer leaves it in F.width but
            # stops driving it (only the words are assigned), so reading it gives
            # zero -- that cost 582 mismatches from cycle 206.  Instead CREATE a
            # driven aggregate net with exactly one definition.  The definition
            # task still reads N words and is over the register limit, but those
            # words now have a single consumer, which makes them PRIVATE, and
            # private variables are precisely what Lotus's overflow() can spill.
            agg = base + '__agg'
            if agg not in F.assigns:
                F.width[agg] = cnt * 32
                F.assigns[agg] = [(None, None, cnt * 32, m.group(0))]
                F.deps[agg] = set(parts)
                n[0] += 1
            return agg
        return _AGG.sub(sub, e)

    for k, al in list(F.assigns.items()):
        new_al, ch = [], False
        for idx, lsb, w, rhs in al:
            r2 = fold(rhs)
            if r2 != rhs: ch = True
            new_al.append((idx, lsb, w, r2))
        if ch:
            F.assigns[k] = new_al
            F.deps[k] = {t for t in _IDENT.findall(' '.join(str(a[3]) for a in new_al))
                         if t in F.width or t in F.regs or t in F.mems
                         or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
    for k, seq in list(F.regseq.items()):
        new_seq, ch = [], False
        for idx, lsb, w, rhs, g in seq:
            r2, g2 = fold(rhs), fold(g)
            if r2 != rhs or g2 != g: ch = True
            new_seq.append((idx, lsb, w, r2, g2))
        if ch:
            F.regseq[k] = new_seq
            txt = ' '.join(str(x) for e in new_seq for x in e if isinstance(x, str))
            F.regdeps[k] = {t for t in _IDENT.findall(txt)
                            if t in F.width or t in F.regs or t in F.mems
                            or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
    return n[0]


# NOTE(claude): helpers for the N-lane memory slicer.  They live outside
# slice_wide_mems so the original two-lane path can stay exactly as it was.
def _mem_word_expr(x, w, i):
    """the i-th 32-bit word of the value `x`, which is declared `w` bits wide"""
    if w > 64:                                     # already N 32-bit words
        return f'({x})[{i}]' if i < (w + 31) // 32 else '0u'
    if w > 32:
        if i == 0: return f'(uint32_t)({x})'
        if i == 1: return f'(uint32_t)(((unsigned long long)({x})) >> 32)'
        return '0u'
    return f'({x})' if i == 0 else '0u'


def _agg_parts(e, nw):
    """`W<nw>{t0, ... t(nw-1)}` -> the token list, else None.

    Only a list of BARE tokens is accepted: a nested template argument list
    (`wsextend<3,2>(...)`) hides a comma that a depth count over (), [] and {}
    would not see, and mis-splitting it would silently corrupt the value."""
    m = re.fullmatch(r'W<(\d+)>\{(.*)\}', e.strip(), re.S)
    if not m or int(m.group(1)) != nw: return None
    parts, d, last = [], 0, 0
    s = m.group(2)
    for i, ch in enumerate(s):
        if ch in '([{': d += 1
        elif ch in ')]}': d -= 1
        elif ch == ',' and d == 0: parts.append(s[last:i]); last = i + 1
    parts.append(s[last:])
    parts = [p.strip() for p in parts]
    if len(parts) != nw or not all(re.fullmatch(r'\w+', p) for p in parts): return None
    return parts


def _scan_mem_reads(e, qn):
    """yield (start, end, index, word) for every `qn[...]` / `qn[...][k]` read.

    Bracket-matched rather than regex'd: the index of a memory read can itself
    contain a subscript, and the 96-bit register file is read one WORD at a
    time (`mem_Qq[i][2]`), which a regex over `[^][]+` would mis-parse."""
    i, L, out = 0, len(e), []
    while True:
        j = e.find(qn, i)
        if j < 0: return out
        k = j + len(qn)
        if (j and (e[j-1].isalnum() or e[j-1] == '_')) or (k < L and (e[k].isalnum() or e[k] == '_')):
            i = k; continue                       # a longer identifier
        if k >= L or e[k] != '[':
            out.append((j, k, None, None)); i = k; continue
        d, p = 0, k
        while p < L:
            if e[p] == '[': d += 1
            elif e[p] == ']':
                d -= 1
                if d == 0: break
            p += 1
        if p >= L: out.append((j, k, None, None)); i = k; continue
        idx, q, word = e[k+1:p], p + 1, None
        if q < L and e[q] == '[':
            r = e.find(']', q)
            if r > 0 and e[q+1:r].isdigit(): word, q = int(e[q+1:r]), r + 1
        out.append((j, q, idx, word)); i = q


def _rewrite_mem_reads(e, qn, lanes, nw):
    """rebuild every read of the sliced memory out of its lanes"""
    out, pos = [], 0
    for a, b, idx, word in _scan_mem_reads(e, qn):
        if idx is None: continue
        out.append(e[pos:a])
        if word is not None and word < nw:
            out.append(f'{lanes[word]}{QS}[{idx}]')     # one lane, one register
        else:
            agg = 'W<%d>{' % nw + ', '.join(f'{l}{QS}[{idx}]' for l in lanes) + '}'
            out.append(agg + (f'[{word}]' if word is not None else ''))
        pos = b
    out.append(e[pos:])
    return ''.join(out)


def _mem_unsliceable(F, qn):
    """True when some read of `qn` is not a plain element read, so rebuilding
    the value out of lanes would not be exact (a whole-array read, or an array
    index that is itself a read of the same array)."""
    def bad(e):
        if not isinstance(e, str) or qn not in e: return False
        return any(idx is None for _a, _b, idx, _w in _scan_mem_reads(e, qn))
    for al in F.assigns.values():
        for idx, lsb, _w, rhs in al:
            if bad(rhs): return True
            if any(isinstance(x, str) and qn in x for x in (idx, lsb)): return True
    for sq in F.regseq.values():
        for idx, lsb, _w, rhs, g in sq:
            if bad(rhs) or bad(g): return True
            if any(isinstance(x, str) and qn in x for x in (idx, lsb)): return True
    return False


def slice_wide_mems(F, pattern, budget=None):
    """Split a memory named by `pattern` into N 32-bit lanes, N = ceil(ew/32).

    BOOM's 4-port integer register file is one task of 18 registers:
      memory Qq + Dd (2) + 4 ports x (index 1 + enable 1 + 64-bit data 2) = 18
    and Lotus's cap is 15.  No expression splitting helps -- it is a multi-port
    memory write, not an expression.

    Splitting the MEMORY alone does not help: each lane still reads the 64-bit
    data (2 registers), giving 18 again.  So the data values are split too, into
    one 32-bit net per lane.  Each lane task then reads only its own word:
      lane Qq + Dd (2) + 4 x (index 1 + enable 1 + word 1) = 14   <= 15

    Reads of the whole element recombine the lanes, which costs one extra
    register at each read site -- cheap, since there are few of them.

    NOTE(claude): generalised from two lanes to N.  megaboom's FP register file
    is 65 bits wide (4 ports), so `ctype` gives it a `W<3>` element and the old
    `32 < ew <= 64` test skipped it: 2 + 4 x (1 + 1 + 3) = 22 registers.  Three
    lanes bring it to 2 + 4 x (1 + 1 + 1) = 14.  Because a wide element is a
    `W<3>` aggregate and not an integer, the two-lane shift/or recombination
    does not generalise; a W<> brace initialiser over the lanes does, and a read
    of a single WORD (which is what the bit-slicer leaves behind) collapses to a
    read of that one lane.  The 33..64-bit path below is untouched.
    """
    import re as _re
    n = 0

    def _deps(sq):
        d = set()
        for idx, _l, _w, rhs, g in sq:
            for e in (idx, rhs, g):
                if isinstance(e, str): d |= {t for t in _IDENT.findall(e) if t in F.width
                                             or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
        return d

    made = []
    for m in [k for k in F.mems if _re.search(pattern, k)]:
        ew, cnt = F.mems[m]
        if ew <= 32: continue
        seq = F.regseq.get(m, [])
        if any(lsb is not None for _i, lsb, _w, _r, _g in seq): continue
        if ew <= 64:
            # ------------------------------------------------ original 2 lanes
            lo, hi = m + '__w0', m + '__w1'
            F.mems[lo] = (32, cnt); F.mems[hi] = (32, cnt)
            slo, shi = [], []
            for idx, _lsb, _w, rhs, g in seq:
                if idx is None:            # whole-array assignment: split elementwise
                    slo.append((None, None, 32, rhs, g)); shi.append((None, None, 32, rhs, g)); continue
                # give each 64-bit data value its own pair of 32-bit nets, so a lane
                # task reads one register instead of two
                half_lo, half_hi = f'{rhs}__mlo', f'{rhs}__mhi'
                if half_lo not in F.assigns:
                    F.width[half_lo] = 32; F.width[half_hi] = 32
                    F.assigns[half_lo] = [(None, None, 32, f'(uint32_t)({rhs})')]
                    F.assigns[half_hi] = [(None, None, 32,
                                           f'(uint32_t)(((unsigned long long)({rhs})) >> 32)')]
                    F.deps[half_lo] = {rhs}; F.deps[half_hi] = {rhs}
                slo.append((idx, None, 32, half_lo, g))
                shi.append((idx, None, 32, half_hi, g))
            F.regseq[lo], F.regseq[hi] = slo, shi
            F.regdeps[lo] = _deps(slo) | {lo + QS}
            F.regdeps[hi] = _deps(shi) | {hi + QS}
            del F.mems[m]; F.regseq.pop(m, None); F.regdeps.pop(m, None)

            # every read of the whole element recombines the two lanes
            rd = _re.compile(_re.escape(m + QS) + r'\[([^\[\]]+)\]')
            def fix(e, rd=rd, m=m, lo=lo, hi=hi):
                if not isinstance(e, str) or (m + QS) not in e: return e
                return rd.sub(lambda mo: (f'((((unsigned long long){hi}{QS}[{mo.group(1)}]) << 32) '
                                          f'| (unsigned long long){lo}{QS}[{mo.group(1)}])'), e)
            made += [lo, hi]
        else:
            # ------------------------------------------- NOTE(claude): N lanes
            nw = (ew + 31) // 32
            qn = m + QS
            lanes = [f'{m}__w{i}' for i in range(nw)]
            if any(idx is None for idx, _l, _w, _r, _g in seq): continue
            if any(L in F.mems or L in F.width or L in F.regs for L in lanes): continue
            if _mem_unsliceable(F, qn): continue
            for L in lanes: F.mems[L] = (32, cnt)
            sl = [[] for _ in range(nw)]
            for idx, _lsb, w, rhs, g in seq:
                parts = _agg_parts(rhs, nw)        # already one net per word?
                if parts is None:
                    src = rhs
                    if not _re.fullmatch(r'\w+', src):
                        src = f'{m}__mv{len(F.assigns)}'
                        F.width[src] = w or ew
                        F.assigns[src] = [(None, None, w or ew, rhs)]
                        F.deps[src] = {t for t in _IDENT.findall(rhs) if t in F.width
                                       or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
                    sb = src[:-len(QS)] if src.endswith(QS) else src
                    sw = F.width.get(src, F.width.get(sb, w or ew))
                    parts = []
                    for i in range(nw):
                        nm = f'{src}__m{i}'
                        if nm not in F.assigns:
                            F.width[nm] = 32
                            F.assigns[nm] = [(None, None, 32, _mem_word_expr(src, sw, i))]
                            F.deps[nm] = {src}
                        parts.append(nm)
                for i in range(nw):
                    sl[i].append((idx, None, 32, parts[i], g))
            for i, L in enumerate(lanes):
                F.regseq[L] = sl[i]
                F.regdeps[L] = _deps(sl[i]) | {L + QS}
            del F.mems[m]; F.regseq.pop(m, None); F.regdeps.pop(m, None)

            def fix(e, qn=qn, lanes=lanes, nw=nw):
                if not isinstance(e, str) or qn not in e: return e
                return _rewrite_mem_reads(e, qn, lanes, nw)
            made += lanes

        for k, al in list(F.assigns.items()):
            na = [(i, l, w, fix(r)) for i, l, w, r in al]
            if na != al:
                F.assigns[k] = na
                F.deps[k] = {t for t in _IDENT.findall(' '.join(str(a[3]) for a in na))
                             if t in F.width or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
        for k, sq in list(F.regseq.items()):
            ns = [(i, l, w, fix(r), fix(g)) for i, l, w, r, g in sq]
            if ns != sq:
                F.regseq[k] = ns; F.regdeps[k] = _deps(ns) | ({k + QS} if k in F.mems or k in F.regs else set())
        n += 1

    # NOTE(claude): lane splitting divides the DATA, not the PORT COUNT, and
    # megaboom's integer register file has six write ports: 2 + 6 x (index 1 +
    # enable 1 + word 1) = 20, still over the cap.  Fold each port's enable into
    # its index -- one extra bit above the index bits -- so a port costs two
    # registers instead of three and the lane lands on 2 + 6 x 2 = 14.  Only
    # memories that are ALREADY over budget are touched, so anything that builds
    # today is left byte-identical.
    if budget:
        shared = {}
        for m in sorted(k for k in F.mems if k in made or _re.search(pattern, k)):
            if _mem_write_cost(F, m) > budget:
                _pack_mem_enables(F, m, shared)
    return n


def _mem_write_cost(F, m):
    ins = F.regdeps.get(m, set()) | {m + QS}
    return sum(regcost(F, x) for x in ins) + regcost(F, m + DS)


def _pack_mem_enables(F, m, shared):
    """NOTE(claude): rewrite `if (g) mem[i] = v;` as `if (p >> B) mem[p & M] = v;`
    with `p = i | (g << B)`, B the index width.  Exact: `p & M` is `i` bit for
    bit and `p >> B` is `g`, so neither the value written nor the priority order
    between ports changes -- but the task reads one register per port instead of
    two, which is what brings a six-port register file under the cap."""
    import re as _re
    seq = F.regseq.get(m, [])
    if not seq: return False
    ew, cnt = F.mems[m]
    ib = max(1, (cnt - 1).bit_length())
    for idx, lsb, _w, _r, _g in seq:
        if lsb is not None or not isinstance(idx, str) or not _re.fullmatch(r'\w+', idx):
            return False
        b = idx[:-len(QS)] if idx.endswith(QS) else idx
        iw = F.width.get(idx, F.width.get(b))
        if iw is None: return False
        ib = max(ib, iw)
    if ib + 1 > 32: return False
    flag, mask = 1 << ib, (1 << ib) - 1
    ns = []
    for idx, _lsb, w, rhs, g in seq:
        e = (f'((uint32_t)({idx}) | {flag}u)' if g is None
             else f'((uint32_t)({idx}) | (({g}) ? {flag}u : 0u))')
        # NOTE(claude): key the cache on the index width too -- two memories
        # can share an index net but not an index WIDTH, and the packed net's
        # flag bit sits at that width.
        p = shared.get((ib, e))
        if p is None:
            p = f'{m}__pw{len(ns)}'
            while p in F.width or p in F.assigns: p += '_'
            F.width[p] = ib + 1
            F.assigns[p] = [(None, None, ib + 1, e)]
            F.deps[p] = {t for t in _IDENT.findall(e) if t in F.width
                         or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
            shared[(ib, e)] = p
        ns.append((f'({p} & 0x{mask:x}u)', None, w, rhs, f'(({p} >> {ib}) & 1)'))
    F.regseq[m] = ns
    d = set()
    for idx, _l, _w, rhs, g in ns:
        for e in (idx, rhs, g):
            if isinstance(e, str): d |= {t for t in _IDENT.findall(e) if t in F.width
                                         or t[:-len(QS)] in F.regs or t[:-len(QS)] in F.mems}
    F.regdeps[m] = d | {m + QS}
    return True


def ternary_regs(F, budget):
    """Fold a register's guarded update chain into one nested ternary.

    The emitter renders a priority mux the way the Verilog reads it --
    `d = q; if (g1) d = v1; if (g2) d = v2; ...` -- so one register's update can
    be six statements reading ~18 distinct nets.  No single expression is wide,
    so split_wide_exprs has nothing to cut, yet the task busts the register
    budget and Lotus cannot spill it (most of those inputs are neither private
    to the task nor local to the tile).

    Folding it into `d = (g2 ? v2 : (g1 ? v1 : q))` -- later writes OUTERMOST,
    which is what preserves last-write-wins -- gives the ternary splitter a
    handle.  Only applied to plain full-width assignments (no memory index, no
    part-select) and only where the register is actually over budget.
    """
    known = (set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems})

    def refs(e):
        return {t for t in _IDENT.findall(e) if t in known} if isinstance(e, str) else set()

    n = 0
    for r in list(F.regseq):
        seq = F.regseq[r]
        if len(seq) < 2: continue
        if any(idx is not None or lsb is not None for idx, lsb, _w, _rhs, _g in seq):
            continue
        if sum(regcost(F, x) for x in F.regdeps.get(r, ())) <= budget: continue
        expr = r + QS
        for _idx, _lsb, _w, rhs, g in seq:          # in order: later wins
            expr = f"({g} ? {rhs} : {expr})" if g else rhs
        F.regseq[r] = [(None, None, seq[0][2], expr, None)]
        F.regdeps[r] = refs(expr)
        n += 1
    return n


def split_wide_exprs(F, budget):
    """Break a very wide associative expression into a tree of temporaries.

    The instruction decoder reduces 31 distinct terms in one assignment.  No
    packing or cone merging can help -- a single node simply reads 31 values --
    so the expression itself has to be split.  Everything this emitter produces
    is fully parenthesised, which makes the split safe to do on the text.
    """
    # registers and memories are read under their _Qq name, which is NOT in
    # F.width -- leaving them out made a 17-term OR over flops look tiny
    known = (set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems})
    made = [0]

    def refs(e):
        return {t for t in _IDENT.findall(e) if t in known}

    def rcost(r):
        # Lotus's per-task limit is REGISTERS, and a 256-bit operand is eight of
        # them, so a node reading one wide value plus a few narrow ones already
        # busts the budget.  Splitting by register cost moves the narrow work
        # into its own task and leaves the wide operand nearly alone.
        return sum(regcost(F, x) for x in r)

    def rec(e, w):
        r = refs(e)
        if rcost(r) <= budget: return e
        # NOTE(claude): the emitter parenthesises defensively, so a chain often
        # arrives wrapped in several redundant layers -- `((A | B))`.  Every
        # matcher below strips exactly ONE layer, so those chains matched
        # nothing at all.  Peeling is purely textual and cannot change meaning:
        # _strip_outer only removes a `(` that is closed by the FINAL `)`.
        e = _peel1(e)
        def temp(side, tw=None):
            if len(refs(side)) <= 1: return side
            if tw is None:
                # NOTE(claude): the shape-specific rules below (`_top_split`,
                # `_shift_split`, `_ternary_split`) name a side without saying
                # how wide it is, and the statement's width is only right for
                # scalars.  A wide side has its own word count -- the ternary
                # arm `wor(wshl(wresize<7>(..), ..), ..)` of a 240-bit statement
                # is W<7>, not W<8> -- and `_wide_width` reads it off the
                # helper's template parameters exactly, or says None (and then
                # the statement's width is used, exactly as before).
                tw = _wide_width(side)
            tw = tw or w
            t = f"_split{made[0]}"; made[0] += 1
            known.add(t); F.width[t] = tw
            sub = rec(side, tw)
            F.assigns[t] = [(None, None, tw, sub)]
            F.deps[t] = refs(sub)
            return t

        sp = _top_split(e) if os.environ.get('NOINFIX') != '1' else None
        if sp is not None:
            L, op, R = sp
            return f"({temp(L)} {op} {temp(R)})"
        cs = _call_split(e) if os.environ.get('NOCALL') != '1' else None
        if cs is not None:
            f, parts = cs
            # each operand gets a temporary DECLARED AT ITS OWN WIDTH -- these
            # chains nest wresize<36>(wor(...)) where the inner value is W<9>,
            # and a temporary at the outer width would not compile.
            new = [temp(p, _wide_width(p, w)) for p in parts[:2]] + parts[2:]
            return f + '(' + ', '.join(new) + ')'
        ag = _agg_split(e) if os.environ.get('NOAGGSPLIT') != '1' else None
        if ag is not None:
            k, lo, hi, n = ag
            tl = temp(lo, k * 32)
            th = temp(hi, (n - k) * 32)
            return (f"wor(wresize<{n}>({tl}), "
                    f"wshl(wresize<{n}>({th}), {k * 32}, {n * 32}))")
        ca = _cast_split(e) if os.environ.get('NOCAST') != '1' else None
        if ca is not None:
            pre, arg, rest = ca
            t = temp(arg, _wide_width(arg, w))
            return pre + ', '.join([t] + rest) + ')'
        # NOTE(claude): a plain C cast is the wrapper that hid the 32-way
        # concat chains from every other rule.  Cut UNDER the cast and give the
        # temporary the cast OPERAND's own C type (not the statement's width):
        # `(uint32_t)(<unsigned long long expr>)` must keep 64 bits inside, or
        # the hoist silently truncates.  _hoist_width returns None when the
        # type cannot be proved, and then nothing is hoisted.
        pcs = _plaincast_split(e) if os.environ.get('NOPLAINCAST') != '1' else None
        if pcs is not None:
            _T, _X = pcs
            _xw = _hoist_width(_X, F)
            if _xw is not None and len(refs(_X)) > 1:
                return f"({_T}){temp(_X, _xw)}"
        sh = _shift_split(e) if os.environ.get('NOSHIFT') != '1' else None
        if sh is not None:
            L, op, R = sh
            return f"({temp(L)} {op} {R})"
        # NOTE(claude): generic call-argument hoisting, typed exactly.  Covers
        # the helpers the hand-written matchers never listed (wsel64 above all,
        # whose W<8> operand costs eight registers on its own).  An argument is
        # only named when its own C type is PROVABLE, so no width is guessed.
        ac = _anycall_split(e) if os.environ.get('NOANYCALL') != '1' else None
        if ac is not None:
            _pre, _as = ac
            _new, _ch = [], False
            for _a in _as:
                _aw = _hoist_width(_a, F)
                if _aw is not None and len(refs(_a)) > 1:
                    _new.append(temp(_a, _aw)); _ch = True
                else:
                    _new.append(_a)
            if _ch: return _pre + '(' + ', '.join(_new) + ')'
        tr = _ternary_split(e) if os.environ.get('NOTERN') != '1' else None
        if tr is not None:               # a long mux chain, e.g. BTB's brIdx
            C, A, B = tr
            # The CONDITION was never split, and in BOOM's frontend it is the
            # bulk of the expression.  Wrap it as `!= 0` so a 1-bit temporary
            # cannot change truthiness (a plain narrowing temp would turn a
            # condition of 2 into 0).
            tc = temp(f"(({C}) != 0)", 1) if len(refs(C)) > 1 else C
            return f"({tc} ? {temp(A)} : {temp(B)})"
        # NOTE(claude): peel a unary operator.  Its operand keeps its own C
        # type, so it can be named exactly; when it cannot (a narrow cast whose
        # own operand is the big chain) just recurse through it.
        un = _unary_split(e) if os.environ.get('NOUNARY') != '1' else None
        if un is not None:
            _op, _X = un
            _xw = _hoist_width(_X, F)
            if _xw is not None and len(refs(_X)) > 1:
                return f"({_op}{temp(_X, _xw)})"
            # not hoistable as a whole (or a single reference): recurse
            # through it, at the operand's OWN width when that is known.
            _nx = rec(_X, w if _xw is None else _xw)
            if _nx != _X: return f"({_op}{_nx})"
        # NOTE(claude): last resort before giving up -- split at ANY top-level
        # operator, naming each side at its PROVEN C type.  This is what the
        # earlier shape-specific rules could not risk without width inference.
        ti = _typed_infix_split(e) if os.environ.get('NOTYPEDINFIX') != '1' else None
        if ti is not None:
            _L, _op, _R = ti
            _lw, _rw = _hoist_width(_L, F), _hoist_width(_R, F)
            _nl = temp(_L, _lw) if (_lw is not None and len(refs(_L)) > 1) else _L
            _nr = temp(_R, _rw) if (_rw is not None and len(refs(_R)) > 1) else _R
            if _nl != _L or _nr != _R: return f"({_nl} {_op} {_nr})"
        return e

    for n in list(F.assigns):
        al = F.assigns[n]
        if len(al) != 1 or al[0][0] is not None or al[0][1] is not None: continue
        if rcost(F.deps[n]) <= budget: continue
        idx, lsb, w, rhs = al[0]
        new = rec(rhs, w)
        if new != rhs:
            F.assigns[n] = [(idx, lsb, w, new)]
            F.deps[n] = refs(new)

    # Registers too.  BOOM's LSU reduces 24 address-match flops straight into a
    # register's D input; that assignment lives in regseq, not assigns, so the
    # loop above never saw it and the task kept all 24 operands.  Rocket has
    # almost none of these, which is why it only ever had 3 over-limit tasks.
    for r in list(F.regseq):
        seq = F.regseq[r]
        outseq, changed = [], False
        for idx, lsb, w, rhs, guard in seq:
            nrhs = rec(rhs, w) if (rhs and rcost(refs(rhs)) > budget) else rhs
            nguard = (rec(guard, 1) if (guard and rcost(refs(guard)) > budget)
                      else guard)
            if nrhs != rhs or nguard != guard: changed = True
            outseq.append((idx, lsb, w, nrhs, nguard))
        if changed:
            F.regseq[r] = outseq
            d = set()
            for idx, lsb, w, rhs, guard in outseq:
                for e in (idx, lsb, rhs, guard):
                    if isinstance(e, str): d |= refs(e)
            F.regdeps[r] = d
    return made[0]


def load_reg_init(path):
    """Parse a state snapshot (`netname value` per line) into {net: value}.

    NOTE(claude): every register starts at 0 today, so a run begins at the hart's
    reset vector and the first few hundred design cycles are the program's own
    startup -- which is all our measurements ever covered.  Preloading
    architectural state lets a run begin INSIDE the benchmark kernel, which
    matters most for selective execution: the `-s` gain is activity-dependent
    and boot activity is nothing like steady state.
    """
    out = {}
    if not path: return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'): continue
            nm, _, v = line.partition(' ')
            if v: out[nm] = int(v, 0)
    return out


# NOTE(claude): MEMRT=1 switches memory initialisation from a baked-in brace
# initialiser to a runtime read of the same .hex files.  The literal costs ~2
# source chars per byte -- 4.2 MB of text (44% of genrkt_base.cpp) for a 2 MiB
# image, and ~0.5 GiB for a 256 MiB one, which is why DUT DRAM had to be shrunk.
# A memory is passed by POINTER in the tile struct and the image never appears
# in any downstream artifact, so nothing depends on it being a literal.
MEMINIT_PATHS = {}

def load_mem_init(spec):
    """Parse --mem-init=NAME=FILE[,NAME=FILE...] into {netname: [values]}.

    FILE is a $readmemh-style list, one value per line, matching the array's
    element width.  This is how a program image gets into the design: the flow
    ignores Verilog `initial` blocks, so the same lanes the Verilog model loads
    with $readmemh are baked into the generated array initialisers instead.
    """
    out = {}
    if not spec: return out
    for part in spec.split(','):
        if not part: continue
        nm, _, path = part.partition('=')
        MEMINIT_PATHS[nm] = os.path.abspath(path)
        vals = []
        with open(path) as f:
            for line in f:
                line = line.split('//')[0].strip()
                if line: vals.append(int(line, 16))
        out[nm] = vals
    return out


def add_reset(F, cycles=8):
    """Drive only the top-level reset inputs; leave every other input undriven.

    Without this, Lotus folds the undriven `reset` port to a constant 0, so the
    design never sees a reset pulse and starts from the all-zero state -- which
    for Rocket is not reachable (boot PC resets to 0x10040, mstatus.prv to 3,
    the xbar ready-masks to 0x3/0x7/0x1f, ...).  The pulse width matches the
    equivalence testbench (mk_tb.py: rst = c < 8) so the trajectory the Lotus
    build takes is the one that was validated against Verilator.

    Unlike add_stimulus() this leaves the data inputs alone: randomising a
    CPU's memory-port handshake would be worse than tying it off.
    """
    hits = [(nm, w) for nm, w in F.top_in
            if re.search(r'(^|_)(reset|rst)$', nm)
            and nm not in F.assigns and nm not in F.regs]
    if not hits: return 0
    F.width['__cnt'] = 16; F.regs['__cnt'] = 16
    F.regseq['__cnt'] = [(None, None, 16,
                          "(uint16_t)((__cnt" + QS + " < 0xffffu) ? (__cnt" + QS + " + 1u) : 0xffffu)", None)]
    F.regdeps['__cnt'] = {'__cnt' + QS}
    for nm, w in hits:
        F.assigns[nm] = [(None, None, w, f"(uint8_t)(__cnt{QS} < {cycles}u)")]
        F.deps[nm] = {'__cnt' + QS}
    F.top_in = [(nm, w) for nm, w in F.top_in if (nm, w) not in hits]
    return len(hits)


def add_stimulus(F):
    """Drive the top-level inputs from an on-chip LFSR.

    A Lotus benchmark has to be self-contained: nothing outside drives the top
    ports, and Lotus folds an undriven input to a constant (which also makes its
    statistics divide by zero).  This adds a counter for reset and an LCG for
    everything else, so the design actually runs.  It touches only the top
    ports -- every internal task body is unchanged.
    """
    if not F.top_in: return 0
    F.width['__stim'] = 32; F.regs['__stim'] = 32
    F.regseq['__stim'] = [(None, None, 32,
                           "(uint32_t)((__stim" + QS + " * 1664525u) + 1013904223u)", None)]
    F.regdeps['__stim'] = {'__stim' + QS}
    F.width['__cnt'] = 16; F.regs['__cnt'] = 16
    F.regseq['__cnt'] = [(None, None, 16,
                          "(uint16_t)((__cnt" + QS + " < 0xffffu) ? (__cnt" + QS + " + 1u) : 0xffffu)", None)]
    F.regdeps['__cnt'] = {'__cnt' + QS}
    n = 0
    for k, (nm, w) in enumerate(F.top_in):
        if nm in F.assigns or nm in F.regs: continue
        if re.search(r'(^|_)(reset|rst)$', nm):
            e = "(uint8_t)(__cnt" + QS + " < 8u)"
        else:
            sh = (k * 7) % 24
            m = (1 << min(w, 24)) - 1
            e = f"(vshr(__stim{QS}, {sh}u) & 0x{m:x}u)"
        F.assigns[nm] = [(None, None, w, e)]
        F.deps[nm] = {'__stim' + QS if 'stim' in e else '__cnt' + QS}
        n += 1
    F.top_in = []
    return n


def prune_dead(F):
    """Remove combinational nets that nothing reads.

    They would otherwise become task-local variables that are assigned and
    never used -- dead work on a core that has little to spare.
    """
    keep = {n for n, _ in F.top_out}
    used = set(keep)
    for d in F.deps.values(): used |= d
    for d in F.regdeps.values(): used |= d
    removed = 0
    changed = True
    while changed:
        changed = False
        for n in list(F.assigns):
            if n in keep or n in F.regs or n in F.mems: continue
            if n in used: continue
            for d in F.deps.get(n, ()): pass
            del F.assigns[n]; F.deps.pop(n, None); removed += 1; changed = True
        if changed:
            used = set(keep)
            for d in F.deps.values(): used |= d
            for d in F.regdeps.values(): used |= d
    return removed


def fold_constants(F):
    """Inline a net whose only driver is a literal.

    NOTE(claude): radiance's last over-limit task is a 16x1-bit table with 18
    write ports, and 36 of its 39 arguments are nets driven by nothing but a
    constant (`W3_addr = 0x6u`, `W3_data = 0x0u` -- a reset initialisation).
    Nothing could split it: it is not one wide expression but 18 statements,
    and the operands are already single names.  Passing a constant as a task
    ARGUMENT is simply waste, so substitute the literal at every use instead.

    The literal is wrapped in a cast to the NET's own C type.  `(a | n)` with a
    4-bit `n` promotes a uint8_t to int, whereas a bare `0x6u` is unsigned int:
    the same value but a different type, and that difference is observable
    (`<` against a negative int).  With the cast the substitution is a pure
    renaming.  Only scalars are folded; a wide constant is already one register.
    """
    _LIT = re.compile(r'0[xX][0-9a-fA-F]+(?:u|ull)')
    topnames = {n for n, _ in F.top_out}
    const = {}
    for n, al in list(F.assigns.items()):
        if n in F.regs or n in F.mems or n in topnames: continue
        if len(al) != 1: continue
        idx, lsb, w, rhs = al[0]
        if idx is not None or lsb is not None or w > 64: continue
        if not isinstance(rhs, str) or not _LIT.fullmatch(rhs.strip()): continue
        const[n] = f"(({ctype(w)}){rhs.strip()})"
    if not const: return 0

    def sub(e):
        if not isinstance(e, str): return e
        return _IDENT.sub(lambda m: const.get(m.group(0), m.group(0)), e)

    known = (set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems}
             | {m + DS for m in F.mems})

    def refs(txt):
        return {t for t in _IDENT.findall(txt) if t in known}

    for k, al in list(F.assigns.items()):
        if k in const: continue
        new, ch = [], False
        for idx, lsb, w, rhs in al:
            i2, l2, r2 = sub(idx), sub(lsb), sub(rhs)
            if (i2, l2, r2) != (idx, lsb, rhs): ch = True
            new.append((i2, l2, w, r2))
        if ch:
            F.assigns[k] = new
            F.deps[k] = refs(' '.join(str(x) for a in new for x in a
                                      if isinstance(x, str))) - {k}
    for k, sq in list(F.regseq.items()):
        new, ch = [], False
        for idx, lsb, w, rhs, g in sq:
            i2, l2, r2, g2 = sub(idx), sub(lsb), sub(rhs), sub(g)
            if (i2, l2, r2, g2) != (idx, lsb, rhs, g): ch = True
            new.append((i2, l2, w, r2, g2))
        if ch:
            F.regseq[k] = new
            d = refs(' '.join(str(x) for a in new for x in a if isinstance(x, str)))
            F.regdeps[k] = d | ({k + QS} if (k in F.regs or k in F.mems) else set())
    return len(const)


def copy_propagate(F):
    """Remove pure aliases (`a = b` with equal widths).

    Verilog hierarchy produces a lot of them, and each one becomes a task with
    a single input and a single output -- which Lotus rejects, because a task
    must hold more than one register, and a read of an undriven top-level port
    does not count as one.
    """
    alias, n_removed = {}, 0
    topnames = {n for n, _ in F.top_out} | {n for n, _ in F.top_in}
    for n, al in list(F.assigns.items()):
        if n in topnames or n in F.regs or n in F.mems: continue
        if len(al) != 1: continue
        idx, lsb, w, rhs = al[0]
        if idx is not None or lsb is not None: continue
        r = rhs.strip()
        if not _IDENT.fullmatch(r) or r == n: continue
        if F.width.get(n) != F.width.get(r): continue
        alias[n] = r
    if not alias: return 0
    def chase(x, d=0):
        seen = set()
        while x in alias and x not in seen and d < 64:
            seen.add(x); x = alias[x]; d += 1
        return x
    sub = {k: chase(k) for k in alias}
    sub = {k: v for k, v in sub.items() if v != k}
    if not sub: return 0
    # NOTE(claude): was one regex with an alternative per alias.  Python scans
    # alternatives linearly, so with ~115k aliases (largeboom-8c) this pass ran
    # for hours.  The \b...\b guards only ever matched whole identifiers, so
    # tokenising identifiers and looking each up in `sub` is equivalent and
    # O(1) per token instead of O(#aliases).
    _TOKID = re.compile(r'[A-Za-z_]\w*')
    rep = lambda t: _TOKID.sub(lambda m: sub.get(m.group(0), m.group(0)), t) if t else t
    for k in list(F.assigns):
        if k in sub:
            del F.assigns[k]; F.deps.pop(k, None); n_removed += 1; continue
        F.assigns[k] = [(rep(a), rep(b), c, rep(e)) for (a, b, c, e) in F.assigns[k]]
        F.deps[k] = {sub.get(x, x) for x in F.deps[k]} - {k}
    for k in list(F.regseq):
        F.regseq[k] = [(rep(a), rep(b), c, rep(e), rep(g)) for (a, b, c, e, g) in F.regseq[k]]
        F.regdeps[k] = {sub.get(x, x) for x in F.regdeps[k]}
    return n_removed


def part_groups(F, tasks, max_group, ngroups=0):
    """Choose where to cut the task list into part groups.

    The list is already in topological order, so every edge points forward and
    a group is a contiguous run -- the only question is WHERE to cut.  Cutting
    every N tasks (what I did first) slices straight through dense clusters and
    leaves each task reading values produced on another tile, which is exactly
    what Lotus's allocator cannot spill.  So instead: count how many edges span
    each possible cut position and cut where that count is lowest.
    """
    N = len(tasks)
    owner = {}
    for i, t in enumerate(tasks):
        for p in t[2]: owner[p] = i
    inc = [0] * (N + 2)
    for j, t in enumerate(tasks):
        for n in t[1]:
            i = owner.get(n)
            if i is not None and i < j:
                inc[i + 1] += 1; inc[j] -= 1        # edge spans (i, j]
    cross, c = [0] * (N + 1), 0
    for p in range(N + 1):
        c += inc[p]; cross[p] = c

    if ngroups:
        # Aim for a fixed NUMBER of evenly sized groups (one per tile), not a
        # maximum size.  Lotus contracts each part group into a supernode and
        # hands them to PaToH; giving it ~one balanced supernode per tile is
        # what stops it piling thousands of tasks onto a single tile.
        step = N / float(ngroups)
        cuts, prev = [], 0
        for g in range(1, ngroups):
            centre = int(round(g * step))
            lo = max(prev + 1, centre - int(step * 0.35))
            hi = min(N - 1, centre + int(step * 0.35))
            if lo > hi: continue
            best = min(range(lo, hi + 1), key=lambda p: cross[p])
            if best > prev:
                cuts.append(best); prev = best
        return set(cuts), cross

    cuts, start = [], 0
    while N - start > max_group:
        lo = start + max(1, int(max_group * 0.55))
        hi = min(N - 1, start + max_group)
        best = min(range(lo, hi + 1), key=lambda p: cross[p])
        cuts.append(best); start = best
    return set(cuts), cross


def emit(F, tasks, top, prefix, cuts=frozenset(), meminit=None, reginit=None):
    base = os.path.basename(prefix)
    W = lambda n: F.width.get(n, F.width.get(n[:-len(QS)], 32) if (n.endswith(QS) or n.endswith(DS)) else 32)
    def ty(n):
        if (n.endswith(QS) or n.endswith(DS)) and n[:-len(QS)] in F.mems: return f"{base}_{n[:-len(QS)]}_t"
        return ctype(W(n))
    def ismem(n):
        return (n.endswith(QS) or n.endswith(DS)) and n[:-len(QS)] in F.mems
    meminit = meminit or {}
    reginit = reginit or {}

    def initlist(m):
        """Brace-initialiser for memory `m`, or None when it starts at zero."""
        vals = meminit.get(m)
        if not vals: return None
        cnt = F.mems[m][1]
        vals = (list(vals) + [0] * cnt)[:cnt]
        return '{{' + ','.join(str(v) for v in vals) + '}}'

    def decl0(n):
        t = ty(n)
        if ismem(n):
            il = initlist(n[:-len(QS)])
            if il: return f"{t} {n} = {t}{il};"
        if is_wide(W(n)) or ismem(n):
            return f"{t} {n}{{}};"
        return f"{t} {n} = {reginit.get(n, 0)};"

    H = ['// Generated by vl2lotus_part.py -- do not edit.', '#include <cstdint>',
         '#include <array>', '#include "wide.h"', '#include "lotus_task_api.h"', '']
    for m, (ew, cnt) in sorted(F.mems.items()):
        H.append(f"using {base}_{m}_t = std::array<{ctype(ew)}, {cnt}>;")
    H.append('')

    def body(nl, local, sub):
        rx = (re.compile(r'\b(' + '|'.join(map(re.escape, sorted(sub, key=len, reverse=True))) + r')\b')
              if sub else None)
        def S(t):
            return rx.sub(lambda m: sub[m.group(1)], t) if (rx and t) else t
        B = [f"    {decl0(n)}" for n in sorted(local)]
        for nd in nl:
            if nd[0] == 'buf':
                B.append(f"    {sub.get(nd[2], nd[2])} = {S(nd[1])};"); continue
            if nd[0] == 'net':
                n = nd[1]; al = F.assigns[n]
                n = sub.get(n, n)            # absorbed copy writes a private name
                if len(al) == 1 and al[0][0] is None and al[0][1] is None:
                    B.append(f"    {n} = {S(al[0][3])};")
                else:
                    if n not in local: B.append(f"    {n} = {ty(n)}{{}};" if is_wide(W(n)) else f"    {n} = 0;")
                    for idx, lsb, w, rhs in al:
                        t = n + (f"[{S(idx)}]" if idx is not None else '')
                        B.append("    " + (f"{t} = {S(rhs)};" if lsb is None
                                           else rmw(t, S(rhs), S(lsb), w, W(n))))
            else:
                r = nd[1]; d, q = r + DS, r + QS
                d, q = sub.get(d, d), sub.get(q, q)
                B.append(f"    {d} = {S(q)};")
                for idx, lsb, w, rhs, guard in F.regseq[r]:
                    t = d + (f"[{S(idx)}]" if idx is not None else '')
                    st = f"{t} = {S(rhs)};" if lsb is None else rmw(t, S(rhs), S(lsb), w, W(d))
                    B.append(f"    if ({S(guard)}) {st}" if guard else f"    {st}")
        # `sub` is shared with add_fanout_buffers(), whose renames chain
        # (x -> x__fo1 -> x__fo2) and are applied ONE pass on purpose, so a
        # buffered name legitimately survives as another key's value.  Only
        # absorb()'s own renames (value ends '__c') carry the totality
        # requirement: the absorbed net is not an argument of this task
        # (finalize() drops it from `ins` and `outs`), so any surviving
        # reference is a read of something undefined -- the exact unsafety
        # that kept absorb() disabled.  Fail loudly rather than emit wrong RTL.
        _absk = sorted(k for k, v in sub.items() if v.endswith('__c'))
        if _absk:
            leak = re.compile(r'\b(' + '|'.join(map(re.escape, _absk)) + r')\b')
            for ln in B:
                m = leak.search(ln)
                if m:
                    raise AssertionError(
                        "absorb(): rename not total -- original net %r survives in %r"
                        % (m.group(1), ln.strip()))
        return B

    def acc(n):
        # A value wider than 64 bits is already a std::array; passing it
        # PARTIAL makes it a pointer -- one register instead of one per
        # 32-bit word, which is what puts these tasks over the limit.
        if n[:-len(QS)] in F.mems: return 'PARTIAL'
        return 'PARTIAL' if (is_wide(W(n)) and PARTIAL_WIDE) else 'FULL   '

    # Instruction reuse.  One C++ function per DISTINCT task shape rather than
    # one per task.  Lotus maps task index -> function pointer independently,
    # so many tasks may share a function; only the arguments differ.  Shapes
    # are compared after renaming arguments to positional slots (a0, a1, ...)
    # and locals to L0, L1, ...  Constants stay inlined: turning them into
    # arguments would raise reuse from ~2.7x to ~4.4x but costs +92% arguments,
    # which this design cannot afford (it is already over the per-tile budget).
    # Type names are NOT renamed, so tasks over different memories stay apart.
    dedup = os.environ.get('DEDUP', '1') != '0'
    fn_of = []            # task index -> name of the function it calls
    shapes = {}           # (args, body) -> function name
    for i, (nl, ins, outs, local, sub) in enumerate(tasks):
        blines = body(nl, local, sub)
        if not dedup:
            args = ([f"ARG(IN , {acc(n)}, {ty(n)}) {n}" for n in ins] +
                    [f"ARG(OUT, {acc(n)}, {ty(n)}) {n}" for n in outs])
            H.append(f"TASK {base}_t{i}(" + (',\n' + ' ' * 6).join(args) + ') {')
            H += blines
            H.append('}\n')
            fn_of.append(f"{base}_t{i}")
            continue
        ren = {n: f"a{k}" for k, n in enumerate(list(ins) + list(outs))}
        for j, n in enumerate(sorted(local)):
            ren.setdefault(n, f"L{j}")
        rx = re.compile(r'\b(' + '|'.join(map(re.escape, sorted(ren, key=len, reverse=True))) + r')\b')
        sb = lambda t: rx.sub(lambda m: ren[m.group(1)], t)
        cargs = ([f"ARG(IN , {acc(n)}, {ty(n)}) {ren[n]}" for n in ins] +
                 [f"ARG(OUT, {acc(n)}, {ty(n)}) {ren[n]}" for n in outs])
        key = ('\n'.join(cargs), '\n'.join(sb(l) for l in blines))
        fn = shapes.get(key)
        if fn is None:
            fn = f"{base}_f{len(shapes)}"
            shapes[key] = fn
            H.append(f"TASK {fn}(" + (',\n' + ' ' * 6).join(key[0].split('\n')) + ') {')
            H += key[1].split('\n')
            H.append('}\n')
        fn_of.append(fn)
    if dedup:
        print(f"[dedup] {len(tasks)} tasks -> {len(shapes)} functions "
              f"({len(tasks)/max(1,len(shapes)):.2f}x reuse)", file=sys.stderr)

    # NOTE(claude): declarations go to FILE SCOPE and the task() registrations
    # are chunked into part<N>() functions.  Emitting all of them in one main()
    # gave g++ a single function with 225k calls for largeboom-8c: cc1plus ran
    # 37 hours at -O0 and reached 127 GB RSS without finishing.  Many small
    # functions compile in minutes.  GENCHUNK sets the calls per function.
    _chunk = int(os.environ.get('GENCHUNK', '2000'))
    G = ['// Generated by vl2lotus_part.py -- do not edit.', '#include "taskflow.h"',
         f'#include "{base}.h"', '', 'using namespace taskflow;', '',
         '// The Wire/Reg declarations below are file scope, so their constructors',
         '// run before main().  new_part_group()/new_coarse_group() must still be',
         '// emitted FIRST, so issue them from an object declared ahead of them:',
         '// within one translation unit globals are constructed in declaration order.',
         'static struct _LotusInitGroups { _LotusInitGroups() {',
         '    new_part_group(); new_coarse_group();',
         '} } _lotusInitGroups;', '']
    wires = set()
    for _nl, ins, outs, _l, _s in tasks: wires |= set(ins) | set(outs)
    for n in sorted(wires):
        # NOTE(claude): a task argument can be a BARE register/memory name (no
        # _Qq/_Dd suffix), and the suffix-stripping test below misses those, so
        # the name got a Wire declaration here AND a Reg declaration later --
        # 3,139 conflicting declarations on radiance-gemmini.  The BOOM designs
        # never hit it.  The Reg declaration provides the storage, so skip the
        # Wire whenever the name is itself a register or memory.
        if n in F.regs or n in F.mems: continue
        b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else None
        if b in F.mems:  continue
        if b in F.regs:  continue
        G.append(f"Wire<{ty(n)}> {n};")
    for r in sorted(F.regs):
        G.append(f"Reg<{ctype(W(r))}> {r}({ctype(W(r)) + '{}' if is_wide(W(r)) else '0'});")
    _memrt = os.environ.get('MEMRT') == '1'
    if _memrt and any(m in MEMINIT_PATHS for m in F.mems):
        G.append('#include <fstream>')
        G.append('#include <string>')
        G.append('#include <cstdlib>')
        G.append('#include <cstdio>')
        G.append('// Fill a memory from the same $readmemh lanes the Verilog model loads.')
        G.append('// Runs at static-init time, before the Reg that takes it by value.')
        G.append('template <typename A> static A lotus_mem_from_hex(const char* path) {')
        G.append('    A a{};')
        G.append('    std::ifstream f(path);')
        G.append('    if (!f) { std::fprintf(stderr, "[meminit] cannot open %s\\n", path); std::exit(1); }')
        G.append('    std::string line; size_t i = 0;')
        G.append('    while (i < a.size() && std::getline(f, line)) {')
        G.append('        auto c = line.find("//"); if (c != std::string::npos) line.erase(c);')
        G.append('        auto b = line.find_first_not_of(" \\t\\r\\n");')
        G.append('        if (b == std::string::npos) continue;')
        G.append('        auto e = line.find_last_not_of(" \\t\\r\\n");')
        G.append('        a[i++] = (typename A::value_type) std::strtoull(line.substr(b, e-b+1).c_str(), nullptr, 16);')
        G.append('    }')
        G.append('    return a;')
        G.append('}')
    for m in sorted(F.mems):
        if _memrt and m in MEMINIT_PATHS:
            G.append(f'static {base}_{m}_t {m}__init = lotus_mem_from_hex<{base}_{m}_t>("{MEMINIT_PATHS[m]}");')
            G.append(f"Reg<{base}_{m}_t> {m}({m}__init);")
            continue
        il = initlist(m)
        G.append(f"Reg<{base}_{m}_t> {m}({base}_{m}_t{il if il else '{}'});")
    def edge(n):
        b = n[:-len(QS)] if (n.endswith(QS) or n.endswith(DS)) else None
        return b if (b in F.regs or b in F.mems) else n
    grp = int(os.environ.get('PARTGROUP', '0'))
    _parts, _n = [], 0
    for i, (_nl, ins, outs, _l, _s) in enumerate(tasks):
        if i % _chunk == 0:
            if _parts: G.append('}')
            G.append(f'static void part{_n}() {{'); _parts.append(_n); _n += 1
        if (i in cuts) or (grp and i and i % grp == 0):
            G.append('    new_part_group();')
        G.append(f"    task({fn_of[i]},\n         " +
                 ',\n         '.join([edge(n) for n in ins] + [edge(n) for n in outs]) + ');')
    if _parts: G.append('}')
    G.append('')
    G.append('int main() {')
    for k in _parts: G.append(f'    part{k}();')
    G.append('}')

    S = ['// Generated by vl2lotus_part.py -- reference executor.', '#pragma once',
         '#include <cstdint>', '#include <array>', '#include <cstdio>', f'#include "{base}.h"', '',
         f'struct Sim_{top} {{']
    fields = set(wires) | {n for n, _ in F.top_in} | {n for n, _ in F.top_out}
    for r in F.regs: fields |= {r + QS, r + DS}
    for m in F.mems: fields |= {m + QS, m + DS}
    for n in sorted(fields): S.append('    ' + decl0(n))
    S.append('    void comb() {')
    for m in sorted(F.mems): S.append(f"        {m}{DS} = {m}{QS};")
    for i, (_nl, ins, outs, _l, _s) in enumerate(tasks):
        S.append(f"        {fn_of[i]}(" + ', '.join(ins + outs) + ');')
    S.append('    }')
    S.append('    void commit() {')
    for r in sorted(F.regs): S.append(f"        {r}{QS} = {r}{DS};")
    for m in sorted(F.mems): S.append(f"        {m}{QS} = {m}{DS};")
    S.append('    }')
    # NOTE(claude): dump() writes the same `netname value` format load_reg_init
    # reads, so: run the reference executor to the point of interest, dump, then
    # re-emit with --reg-init=<that file> to start a Lotus run from there.
    S.append('    void dump(FILE* f) const {')
    for n in sorted(fields):
        if ismem(n) or is_wide(W(n)): continue
        S.append(f'        fprintf(f, "{n} %llu\\n", (unsigned long long){n});')
    S.append('    }')
    S.append('};\n')
    S += [f'struct Sim {{', f'    Sim_{top} top;', '    Sim(int = 0) {}',
          '    void eval() { top.comb(); }',
          '    void tick() { eval(); top.commit(); }', '};']

    open(prefix + '.h', 'w').write('\n'.join(H))
    open(os.path.join(os.path.dirname(prefix) or '.', 'gen' + base + '.cpp'), 'w').write('\n'.join(G))
    open(prefix + '_sim.h', 'w').write('\n'.join(S))


def main():
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    opt = {x.split('=', 1)[0]: x.split('=', 1)[1] for x in sys.argv[1:] if '=' in x and x.startswith('--')}
    xml, top, prefix = a[0], a[1], a[2]
    cost      = opt.get('--cost', 'args')        # 'args' or 'regs'
    max_args  = int(opt.get('--max-args', 15 if cost == 'args' else 11))
    max_stmts = int(opt.get('--max-stmts', 32))
    F = FL.flatten(xml, top)
    nsliced = 0
    if opt.get('--slice', '1') != '0':
        sl = bitslice.Slicer(F, QS, DS); sl.plan(); nsliced = sl.apply()
    if opt.get('--stimulus', '0') == '1':
        nstim = add_stimulus(F)
    elif opt.get('--reset', '0') != '0':
        nstim = add_reset(F, int(opt.get('--reset', '8')))
    else:
        nstim = 0
    ncopy = copy_propagate(F)
    # NOTE(claude): inline literal-driven nets before the dead-net sweep, so the
    # nets themselves disappear instead of becoming task arguments.
    nconst = fold_constants(F) if opt.get('--fold-const', '1') != '0' else 0
    ndead = prune_dead(F)
    # NOTE(claude): the slicer now needs the per-task register budget so it can
    # tell a lane that is still over the cap (a six-port register file) from one
    # that is already fine, and only rewrite the former.
    nsm = slice_wide_mems(F, opt['--slice-mem'], max_args) if opt.get('--slice-mem') else 0
    nagg = fold_word_aggregates(F) if opt.get('--fold-agg', '1') != '0' else 0
    _budget = int(opt.get('--split', max(2, max_args // 2)))
    ntern = ternary_regs(F, _budget) if opt.get('--tern', '1') != '0' else 0
    if GENTREE or os.environ.get('GENTREE', '0') not in ('', '0'):
        gst = gen_tree(F, os.environ.get('GENTREE', '1'))
        print(f"[gentree] mode={os.environ.get('GENTREE')} {gst}", file=sys.stderr)
    if LEVELPACK:
        print("[levelpack] level-aware packing ON", file=sys.stderr)
    nsplit = split_wide_exprs(F, _budget)
    tasks = partition(F, max_args, max_stmts, cost)
    if os.environ.get('DEPTH_DIAG') == '1':
        # Node-level combinational depth vs task-level depth.  The gap is the
        # headroom for chain-aware packing: a linear run of nodes packed into
        # ONE task needs only its entry and exit as registers -- intermediates
        # become task locals -- so depth can shrink far more than the 15-reg
        # cap would suggest.
        prod = {}
        for n in F.assigns:
            if n not in F.regs and n not in F.mems: prod[n] = ('net', n)
        for r in F.regs: prod[r + DS] = ('reg', r)
        for m in F.mems: prod[m + DS] = ('mem', m)
        depth = {}
        # NOTE(claude): `onpath` is a CYCLE GUARD and it is not optional.  This
        # DFS has no termination proof on a cyclic graph: with a combinational
        # loop A->B->A, neither ever enters `depth`, so each is re-pushed from
        # the other forever and `st` grows without bound.  Post-synthesis LUT
        # netlists do contain such loops, and this hung the emit for 9 h at
        # 92 GB (and largeboom's for 2.5 h at 87 GB) -- in a DIAGNOSTIC pass,
        # before any real work.  A back-edge is cut by treating an on-path node
        # as depth 0, which is what a longest-path measure can do on a cycle.
        onpath, ncyc = set(), [0]
        def nd_depth(nd):
            st = [(nd, False)]
            while st:
                cur, done = st.pop()
                if cur in depth:
                    onpath.discard(cur); continue
                deps = (F.deps[cur[1]] if cur[0] == 'net'
                        else F.regdeps.get(cur[1], set()))
                if done:
                    onpath.discard(cur)
                    best = 0
                    for d in deps:
                        q = prod.get(d)
                        if q is not None and q[0] == 'net': best = max(best, depth.get(q, 0))
                    depth[cur] = best + 1
                    continue
                pend = []
                for d in deps:
                    q = prod.get(d)
                    if q is None or q[0] != 'net' or q in depth: continue
                    if q in onpath: ncyc[0] += 1; continue      # back edge: cut it
                    pend.append(q)
                if not pend:
                    best = 0
                    for d in deps:
                        q = prod.get(d)
                        if q is not None and q[0] == 'net': best = max(best, depth.get(q, 0))
                    depth[cur] = best + 1
                else:
                    onpath.add(cur)
                    st.append((cur, True))
                    for q in pend: st.append((q, False))
        for nd in list(prod.values()): nd_depth(nd)
        if ncyc[0]:
            print(f"[depth] combinational back-edges cut : {ncyc[0]:,}", file=sys.stderr)
        nmax = max(depth.values()) if depth else 0
        import statistics as _st, collections as _c
        npt = [len(t[0]) for t in tasks]
        # task-level depth over the same-cycle task DAG
        def outname(nd): return nd[1] if nd[0] == 'net' else nd[1] + DS
        def depsof(nd):
            return (F.deps[nd[1]] if nd[0] == 'net'
                    else (F.regdeps.get(nd[1], set()) | {nd[1] + QS}))
        town = {}
        for i, t in enumerate(tasks):
            for nd in t[0]: town[outname(nd)] = i
        tsucc = _c.defaultdict(set); tindeg = _c.defaultdict(int)
        for i, t in enumerate(tasks):
            own = {outname(nd) for nd in t[0]}
            for nd in t[0]:
                for d in depsof(nd):
                    j = town.get(d)
                    if j is not None and j != i and d not in own and i not in tsucc[j]:
                        tsucc[j].add(i); tindeg[i] += 1
        import collections as _cc
        q = _cc.deque(i for i in range(len(tasks)) if tindeg[i] == 0)
        td = {i: 1 for i in range(len(tasks))}
        while q:
            u = q.popleft()
            for v in tsucc[u]:
                td[v] = max(td[v], td[u] + 1); tindeg[v] -= 1
                if tindeg[v] == 0: q.append(v)
        tdep = max(td.values()) if td else 0
        print(f"[depth] node-level combinational depth : {nmax}", file=sys.stderr)
        print(f"[depth] tasks                          : {len(tasks)}  nodes/task mean {_st.mean(npt):.1f}", file=sys.stderr)
        print(f"[depth] TASK-level depth               : {tdep}", file=sys.stderr)
        print(f"[depth] nodes/task on critical path    : {nmax/max(1,tdep):.2f}", file=sys.stderr)
        print(f"[depth] projected cyc/design-cycle @119/hop : {tdep*119:,}", file=sys.stderr)
    if os.environ.get('NOFO') != '1': tasks = add_fanout_buffers(F, tasks, max_args=max_args)
    gsz = int(opt.get('--group', os.environ.get('GROUP', '0')))
    ngrp = int(opt.get('--groups', os.environ.get('NGROUPS', '0')))
    cuts, cross = (part_groups(F, tasks, gsz, ngrp) if (gsz or ngrp)
                   else (frozenset(), None))
    emit(F, tasks, top, prefix, cuts,
         load_mem_init(opt.get('--mem-init', '')),
         load_reg_init(opt.get('--reg-init', '')))
    na = [(len(i) + len(o)) if cost == 'args' else
          sum(regcost(F, n) for n in i) + sum(regcost(F, n) for n in o)
          for _n, i, o, _l, _s in tasks]
    ns = [len(n) for n, _i, _o, _l, _s in tasks]
    print(f"flat nets   : {len(F.width):,}   registers {len(F.regs):,}   memories {len(F.mems):,}")
    print(f"tasks       : {len(tasks):,}   (bit-sliced {nsliced}, splits {nsplit}, aliases {ncopy}, consts {nconst}, ternary {ntern}, agg {nagg}, memsplit {nsm}, stimulus {nstim}, dead {ndead})")
    print(f"{cost:>4}/task   : max {max(na)}  mean {sum(na)/len(na):.1f}   (limit {max_args})")
    print(f"nodes/task  : max {max(ns)}  mean {sum(ns)/len(ns):.1f}")
    print(f"over limit  : {sum(1 for x in na if x > max_args)}")
    if cuts:
        cut_cost = sum(cross[p] for p in sorted(cuts))
        step = len(tasks) // (len(cuts) + 1)
        even = [min(len(cross) - 1, (k + 1) * step) for k in range(len(cuts))]
        print(f"part groups : {len(cuts)+1}   edges cut {cut_cost}"
              f"   (evenly spaced would cut {sum(cross[p] for p in even)})")
    if F.skipped: print("notes:", dict(F.skipped))

main()

#!/usr/bin/env python3
"""Decide task granularity with mt-KaHyPar instead of the greedy cone packer.

Nodes are the same units the emitter uses (one per combinational net, register
and memory).  A hyperedge is a produced value: {producer} + {consumers}, so
minimising cut literally minimises the number of values crossing task
boundaries -- i.e. task ARGUMENTS, which is the quantity Lotus caps at 15.

Reports, for each k: the per-task register distribution, how many tasks break
the 15-register cap, and whether the quotient graph is acyclic.
"""
import sys, os, collections, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flatten as FL, bitslice
import mtkahypar

XML  = sys.argv[1]
TOP  = sys.argv[2]
KS   = [int(x) for x in sys.argv[3].split(',')]
QS, DS = '_Qq', '_Dd'

def ctype_w(w): return max(1, (w + 31) // 32)

t0 = time.time()
F = FL.flatten(XML, TOP)
sl = bitslice.Slicer(F, QS, DS); sl.plan(); sl.apply()
print(f"flatten+slice {time.time()-t0:.0f}s: nets {len(F.width):,} regs {len(F.regs):,} mems {len(F.mems):,}", flush=True)

# ---- nodes: same units the emitter partitions ----
nodes, prod = [], {}
for n in F.assigns:
    if n in F.regs or n in F.mems: continue
    prod[n] = len(nodes); nodes.append(('net', n))
for r in F.regs:
    prod[r + DS] = len(nodes); nodes.append(('reg', r))
for m in F.mems:
    prod[m + DS] = len(nodes); nodes.append(('mem', m))

def depsof(nd):
    if nd[0] == 'net': return F.deps.get(nd[1], set())
    return F.regdeps.get(nd[1], set()) | {nd[1] + QS}

def regcost(name):
    b = name[:-len(QS)] if (name.endswith(QS) or name.endswith(DS)) else None
    if b in F.mems: return 1
    w = F.width.get(name, F.width.get(b, 32))
    if w > 64: return 1                       # PARTIAL_WIDE: passed as a pointer
    return ctype_w(w)

# ---- hyperedges: one per produced value = {producer} + {consumers} ----
readers = collections.defaultdict(set)
for i, nd in enumerate(nodes):
    for d in depsof(nd):
        if d in prod: readers[d].add(i)
hedges, hnames = [], []
for val, rs in readers.items():
    p = prod[val]
    pins = sorted(rs | {p})
    if len(pins) > 1:
        hedges.append(pins); hnames.append(val)
print(f"hypergraph: {len(nodes):,} nodes, {len(hedges):,} hyperedges", flush=True)

nw = [1] * len(nodes)
ew = [regcost(v) for v in hnames]             # cutting a wide value costs more

init = mtkahypar.initialize(int(os.environ.get('NTHREADS', '32')))
mtkahypar.set_seed(1)

for k in KS:
    t = time.time()
    # LARGE_K is the preset meant for thousands of blocks, which is our regime
    ctx = init.context_from_preset(mtkahypar.PresetType.LARGE_K)
    ctx.set_partitioning_parameters(k, float(os.environ.get('EPS', '0.05')),
                                    mtkahypar.Objective.KM1)
    ctx.logging = False
    hg = init.create_hypergraph(ctx, len(nodes), len(hedges), hedges, nw, ew)
    ph = hg.partition(ctx)
    part = [ph.block_id(i) for i in range(len(nodes))]

    # per-part register cost = boundary values in + out
    members = collections.defaultdict(list)
    for i, p in enumerate(part): members[p].append(i)
    cost = collections.Counter()
    for p, ms in members.items():
        S = set(ms)
        ins = set()
        for i in ms:
            for d in depsof(nodes[i]):
                if d not in prod or prod[d] not in S: ins.add(d)
        outs = set()
        for i in ms:
            nd = nodes[i]
            val = nd[1] if nd[0] == 'net' else nd[1] + DS
            if any(r not in S for r in readers.get(val, ())) or not readers.get(val):
                outs.add(val)
        cost[p] = sum(regcost(x) for x in ins) + sum(regcost(x) for x in outs)

    # quotient-graph acyclicity
    qedges = set()
    for i, nd in enumerate(nodes):
        if nd[0] != 'net': continue           # flop/mem edges are cross-cycle
        for d in depsof(nd):
            j = prod.get(d)
            if j is None or nodes[j][0] != 'net': continue
            if part[j] != part[i]: qedges.add((part[j], part[i]))
    adj = collections.defaultdict(list)
    for a, b in qedges: adj[a].append(b)
    colour, cyclic = {}, False
    for s in list(members):
        if colour.get(s): continue
        st = [(s, iter(adj[s]))]; colour[s] = 1
        while st:
            u, it = st[-1]; nxt = None
            for v in it:
                c = colour.get(v, 0)
                if c == 0: nxt = v; break
                if c == 1: cyclic = True
            if nxt is not None: colour[nxt] = 1; st.append((nxt, iter(adj[nxt])))
            else: colour[u] = 2; st.pop()

    vals = sorted(cost.values())
    over = [v for v in vals if v > 15]
    h = collections.Counter(min(v, 20) for v in vals)
    print(f"\n=== k={k:,}  ({time.time()-t:.0f}s) ===")
    print(f"  regs/task: mean {sum(vals)/len(vals):.1f}  median {vals[len(vals)//2]}  max {max(vals)}")
    print(f"  over 15 registers : {len(over):,} / {len(vals):,} ({100*len(over)/len(vals):.1f}%)")
    print(f"  quotient graph    : {'CYCLIC (needs repair)' if cyclic else 'acyclic'}")
    print(f"  nodes/task        : {len(nodes)/k:.1f}")
    print("  distribution:")
    for kk in sorted(h):
        lab = f"{kk:2}" if kk < 20 else ">=20"
        print(f"    {lab} regs: {h[kk]:6,} {'#'*int(50*h[kk]/max(h.values()))}")

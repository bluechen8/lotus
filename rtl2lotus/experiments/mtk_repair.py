#!/usr/bin/env python3
"""mt-KaHyPar task granularity + the two repairs Lotus needs.

1. ACYCLICITY.  Partitioning a DAG does not give an acyclic quotient graph
   (A->B->C with A,C in one block and B in another makes block1->block2->block1).
   Repair: L(n) = max over predecessors p of (L(p) if block(p)==block(n) else
   L(p)+1).  Split each block by L.  Every quotient edge is cross-block, so it
   strictly increases L, hence the quotient graph is a DAG by construction.

2. REGISTER CAP.  Lotus allows 15 argument registers per task.  Split any
   surviving block, in topological order, into chunks that fit.
"""
import sys, os, collections, time, pickle
import functools
print = functools.partial(print, flush=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flatten as FL, bitslice
import mtkahypar

XML, TOP = sys.argv[1], sys.argv[2]
KS = [int(x) for x in sys.argv[3].split(',')]
CAP = int(os.environ.get('CAP', '15'))
QS, DS = '_Qq', '_Dd'
CACHE = 'mtk_cache.pkl'

t0 = time.time()
if os.path.exists(CACHE):
    F = pickle.load(open(CACHE, 'rb')); print(f"loaded cached netlist ({time.time()-t0:.0f}s)", flush=True)
else:
    F = FL.flatten(XML, TOP); sl = bitslice.Slicer(F, QS, DS); sl.plan(); sl.apply()
    try: pickle.dump(F, open(CACHE, 'wb')); 
    except Exception as e: print("cache write failed:", e)
    print(f"flatten+slice {time.time()-t0:.0f}s", flush=True)

nodes, prod = [], {}
for n in F.assigns:
    if n in F.regs or n in F.mems: continue
    prod[n] = len(nodes); nodes.append(('net', n))
for r in F.regs: prod[r + DS] = len(nodes); nodes.append(('reg', r))
for m in F.mems: prod[m + DS] = len(nodes); nodes.append(('mem', m))

def depsof(nd):
    if nd[0] == 'net': return F.deps.get(nd[1], set())
    return F.regdeps.get(nd[1], set()) | {nd[1] + QS}
def regcost(name):
    b = name[:-len(QS)] if (name.endswith(QS) or name.endswith(DS)) else None
    if b in F.mems: return 1
    w = F.width.get(name, F.width.get(b, 32))
    return 1 if w > 64 else max(1, (w + 31)//32)
def outval(i):
    nd = nodes[i]; return nd[1] if nd[0] == 'net' else nd[1] + DS

# combinational predecessors only: flop/mem values cross a cycle boundary
preds = [[] for _ in nodes]
readers = collections.defaultdict(set)
for i, nd in enumerate(nodes):
    for d in depsof(nd):
        j = prod.get(d)
        if j is None: continue
        readers[d].add(i)
        if nodes[j][0] == 'net': preds[i].append(j)

# global topological order over the combinational DAG
indeg = [0]*len(nodes)
succ = collections.defaultdict(list)
for i, ps in enumerate(preds):
    for p in ps: succ[p].append(i); indeg[i] += 1
topo, q = [], [i for i in range(len(nodes)) if indeg[i] == 0]
while q:
    u = q.pop(); topo.append(u)
    for v in succ[u]:
        indeg[v] -= 1
        if indeg[v] == 0: q.append(v)
assert len(topo) == len(nodes), f"comb cycle: {len(topo)} of {len(nodes)}"

hedges, hnames = [], []
for val, rs in readers.items():
    pins = sorted(rs | {prod[val]})
    if len(pins) > 1: hedges.append(pins); hnames.append(val)
nw = [1]*len(nodes); ew = [regcost(v) for v in hnames]
init = mtkahypar.initialize(int(os.environ.get('NTHREADS', '24'))); mtkahypar.set_seed(1)

def block_costs(assign):
    members = collections.defaultdict(list)
    for i, p in enumerate(assign): members[p].append(i)
    cost = {}
    for p, ms in members.items():
        S = set(ms); ins, outs = set(), set()
        for i in ms:
            for d in depsof(nodes[i]):
                if d not in prod or prod[d] not in S: ins.add(d)
            v = outval(i)
            if not readers.get(v) or any(r not in S for r in readers[v]): outs.add(v)
        cost[p] = sum(regcost(x) for x in ins) + sum(regcost(x) for x in outs)
    return members, cost

for k in KS:
    t = time.time()
    ctx = init.context_from_preset(mtkahypar.PresetType.LARGE_K)
    ctx.set_partitioning_parameters(k, 0.05, mtkahypar.Objective.KM1); ctx.logging = False
    hg = init.create_hypergraph(ctx, len(nodes), len(hedges), hedges, nw, ew)
    ph = hg.partition(ctx)
    blk = [ph.block_id(i) for i in range(len(nodes))]

    # ---- how cyclic is it, before repair? ----
    qe = set()
    for i in range(len(nodes)):
        for p in preds[i]:
            if blk[p] != blk[i]: qe.add((blk[p], blk[i]))
    adj = collections.defaultdict(list)
    for a, b in qe: adj[a].append(b)
    idx, low, on, st, sccs, cnt = {}, {}, set(), [], [], [0]
    for root in set(blk):
        if root in idx: continue
        work = [(root, iter(adj[root]))]; idx[root]=low[root]=cnt[0]; cnt[0]+=1; st.append(root); on.add(root)
        while work:
            u, it = work[-1]; adv = None
            for v in it:
                if v not in idx:
                    idx[v]=low[v]=cnt[0]; cnt[0]+=1; st.append(v); on.add(v); adv=v; break
                elif v in on: low[u]=min(low[u], idx[v])
            if adv is not None: work.append((adv, iter(adj[adv])))
            else:
                work.pop()
                if work: low[work[-1][0]] = min(low[work[-1][0]], low[u])
                if low[u] == idx[u]:
                    comp=[]
                    while True:
                        w=st.pop(); on.discard(w); comp.append(w)
                        if w==u: break
                    if len(comp)>1: sccs.append(len(comp))
    nblocks = len(set(blk))
    in_scc = sum(sccs)
    print(f"\n=== k={k:,} ({time.time()-t:.0f}s) ===")
    print(f"  BEFORE repair: {nblocks:,} blocks, quotient edges {len(qe):,}")
    print(f"    cyclic SCCs: {len(sccs):,}  blocks inside them: {in_scc:,} ({100*in_scc/nblocks:.1f}%)"
          f"  largest SCC: {max(sccs) if sccs else 0:,}")
    _, c0 = block_costs(blk)
    v0 = sorted(c0.values())
    print(f"    regs/task mean {sum(v0)/len(v0):.1f} median {v0[len(v0)//2]} max {max(v0)}  over {CAP}: {sum(1 for x in v0 if x>CAP):,}")

    # ---- repair 1: acyclicity by level split ----
    L = [0]*len(nodes)
    for u in topo:
        best = 0
        for p in preds[u]:
            best = max(best, L[p] if blk[p] == blk[u] else L[p]+1)
        L[u] = best
    lab = {}
    a1 = []
    for i in range(len(nodes)):
        key = (blk[i], L[i])
        if key not in lab: lab[key] = len(lab)
        a1.append(lab[key])
    m1, c1 = block_costs(a1)
    v1 = sorted(c1.values())
    print(f"  AFTER acyclicity repair: {len(m1):,} tasks (+{100*(len(m1)-nblocks)/nblocks:.0f}%)")
    print(f"    regs/task mean {sum(v1)/len(v1):.1f} median {v1[len(v1)//2]} max {max(v1)}  over {CAP}: {sum(1 for x in v1 if x>CAP):,}")

    # ---- repair 2: register cap, splitting in topological order ----
    pos = {n: i for i, n in enumerate(topo)}
    a2 = list(a1); nxt = len(m1)
    for p, ms in sorted(m1.items()):
        if c1[p] <= CAP: continue
        ms_sorted = sorted(ms, key=lambda i: pos[i])
        cur, curset = [], set()
        for i in ms_sorted:
            # Lotus forbids one task from mixing combinational nets with
            # register/memory updates (different cycleDelta on the same
            # producer/consumer pair).  Without this the estimate is optimistic.
            if cur and (nodes[i][0] == 'net') != (nodes[cur[0]][0] == 'net'):
                for j in cur: a2[j] = nxt
                nxt += 1; cur, curset = [], set()
            trial = curset | {i}
            ins, outs = set(), set()
            for j in trial:
                for d in depsof(nodes[j]):
                    if d not in prod or prod[d] not in trial: ins.add(d)
                v = outval(j)
                if not readers.get(v) or any(r not in trial for r in readers[v]): outs.add(v)
            cst = sum(regcost(x) for x in ins) + sum(regcost(x) for x in outs)
            if cur and cst > CAP:
                for j in cur: a2[j] = nxt
                nxt += 1; cur, curset = [i], {i}
            else:
                cur.append(i); curset = trial
        for j in cur: a2[j] = nxt
        nxt += 1
    m2, c2 = block_costs(a2)
    v2 = sorted(c2.values())
    over2 = sum(1 for x in v2 if x > CAP)
    # re-verify acyclicity after the cap split
    qe2 = set()
    for i in range(len(nodes)):
        for p in preds[i]:
            if a2[p] != a2[i]: qe2.add((a2[p], a2[i]))
    adj2 = collections.defaultdict(list)
    for a, b in qe2: adj2[a].append(b)
    col, cyc = {}, False
    for s in set(a2):
        if col.get(s): continue
        stk=[(s, iter(adj2[s]))]; col[s]=1
        while stk:
            u,it = stk[-1]; nx=None
            for v in it:
                c=col.get(v,0)
                if c==0: nx=v; break
                if c==1: cyc=True
            if nx is not None: col[nx]=1; stk.append((nx, iter(adj2[nx])))
            else: col[u]=2; stk.pop()
    h = collections.Counter(min(x, 16) for x in v2)
    print(f"  AFTER cap repair: {len(m2):,} tasks   over {CAP}: {over2:,}   quotient: {'CYCLIC' if cyc else 'acyclic'}")
    print(f"    regs/task mean {sum(v2)/len(v2):.1f} median {v2[len(v2)//2]} max {max(v2)}")
    print("    distribution:")
    for kk in sorted(h):
        print(f"      {'>=16' if kk==16 else f'{kk:4}'} regs: {h[kk]:7,} {'#'*int(45*h[kk]/max(h.values()))}")

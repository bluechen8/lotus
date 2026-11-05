#!/usr/bin/env python3
"""After convexifying, merge adjacent blocks back while keeping the quotient
acyclic and the register cost <= CAP.

The level split is blunt: it cuts at EVERY level boundary, including ones that
were never creating a cycle.  A merge pass recovers that.  Acyclicity is kept
by only merging b1->b2 when b2's only quotient predecessor reachable from b1 is
b1 itself -- i.e. no third block sits on a path between them.
"""
import sys, os, collections, time, pickle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flatten as FL, bitslice, mtkahypar
K = int(sys.argv[1]); CAP = 15; QS, DS = '_Qq', '_Dd'
F = pickle.load(open('mtk_cache.pkl','rb'))
nodes, prod = [], {}
for n in F.assigns:
    if n in F.regs or n in F.mems: continue
    prod[n]=len(nodes); nodes.append(('net',n))
for r in F.regs: prod[r+DS]=len(nodes); nodes.append(('reg',r))
for m in F.mems: prod[m+DS]=len(nodes); nodes.append(('mem',m))
def depsof(nd):
    return F.deps.get(nd[1],set()) if nd[0]=='net' else F.regdeps.get(nd[1],set())|{nd[1]+QS}
def rc(name):
    b=name[:-len(QS)] if (name.endswith(QS) or name.endswith(DS)) else None
    if b in F.mems: return 1
    w=F.width.get(name,F.width.get(b,32)); return 1 if w>64 else max(1,(w+31)//32)
def outval(i):
    nd=nodes[i]; return nd[1] if nd[0]=='net' else nd[1]+DS
preds=[[] for _ in nodes]; readers=collections.defaultdict(set)
for i,nd in enumerate(nodes):
    for d in depsof(nd):
        j=prod.get(d)
        if j is None: continue
        readers[d].add(i)
        if nodes[j][0]=='net': preds[i].append(j)
indeg=[0]*len(nodes); succ=collections.defaultdict(list)
for i,ps in enumerate(preds):
    for p in ps: succ[p].append(i); indeg[i]+=1
topo=[]; q=[i for i in range(len(nodes)) if indeg[i]==0]
while q:
    u=q.pop(); topo.append(u)
    for v in succ[u]:
        indeg[v]-=1
        if indeg[v]==0: q.append(v)
hed,hn=[],[]
for val,rs in readers.items():
    pins=sorted(rs|{prod[val]})
    if len(pins)>1: hed.append(pins); hn.append(val)
init=mtkahypar.initialize(24); mtkahypar.set_seed(1)
ctx=init.context_from_preset(mtkahypar.PresetType.LARGE_K)
ctx.set_partitioning_parameters(K,0.05,mtkahypar.Objective.KM1); ctx.logging=False
hg=init.create_hypergraph(ctx,len(nodes),len(hed),hed,[1]*len(nodes),[rc(v) for v in hn])
blk=[hg.partition(ctx).block_id(i) for i in range(len(nodes))]
# convexify
L=[0]*len(nodes)
for u in topo:
    L[u]=max((L[p] if blk[p]==blk[u] else L[p]+1) for p in preds[u]) if preds[u] else 0
lab={}; a=[]
for i in range(len(nodes)):
    key=(blk[i],L[i]); lab.setdefault(key,len(lab)); a.append(lab[key])
def stats(assign,tag):
    mem=collections.defaultdict(list)
    for i,p in enumerate(assign): mem[p].append(i)
    cost={}
    for p,ms in mem.items():
        S=set(ms); ins=set(); outs=set()
        for i in ms:
            for d in depsof(nodes[i]):
                if d not in prod or prod[d] not in S: ins.add(d)
            v=outval(i)
            if not readers.get(v) or any(r not in S for r in readers[v]): outs.add(v)
        cost[p]=sum(rc(x) for x in ins)+sum(rc(x) for x in outs)
    v=sorted(cost.values())
    print(f"  {tag:26} tasks {len(mem):7,}  regs mean {sum(v)/len(v):5.1f} median {v[len(v)//2]:3} max {max(v):3}  over{CAP}: {sum(1 for x in v if x>CAP):,}")
    return mem,cost
print(f"k={K:,}")
stats(blk,"raw mt-KaHyPar")
mem,cost=stats(a,"after convexify")
# greedy merge along quotient edges
t=time.time()
qsucc=collections.defaultdict(set); qpred=collections.defaultdict(set)
for i in range(len(nodes)):
    for p in preds[i]:
        if a[p]!=a[i]: qsucc[a[p]].add(a[i]); qpred[a[i]].add(a[p])
parent={p:p for p in mem}
def find(x):
    while parent[x]!=x: parent[x]=parent[parent[x]]; x=parent[x]
    return x
merged=0
order=sorted(mem, key=lambda p: min(topo.index(i) if False else 0 for i in [0]))  # cheap: iterate as-is
for b1 in list(mem):
    r1=find(b1)
    for b2 in sorted(qsucc.get(b1,())):
        r2=find(b2)
        if r1==r2: continue
        # safe iff b2's quotient predecessors are all inside r1 (no third block between)
        if any(find(p)!=r1 for p in qpred.get(b2,())): continue
        ms=mem[r1]+mem[r2]; S=set(ms); ins=set(); outs=set()
        for i in ms:
            for d in depsof(nodes[i]):
                if d not in prod or prod[d] not in S: ins.add(d)
            v=outval(i)
            if not readers.get(v) or any(r not in S for r in readers[v]): outs.add(v)
        c=sum(rc(x) for x in ins)+sum(rc(x) for x in outs)
        if c>CAP: continue
        parent[r2]=r1; mem[r1]=ms; mem.pop(r2,None)
        qsucc[r1]|=qsucc.get(r2,set()); qpred[r1]|=qpred.get(r2,set())
        merged+=1; r1=find(b1)
a2=[find(x) for x in a]
print(f"  merged {merged:,} pairs in {time.time()-t:.0f}s")
mem2,cost2=stats(a2,"after convex merge")
# verify acyclic
qe=set()
for i in range(len(nodes)):
    for p in preds[i]:
        if a2[p]!=a2[i]: qe.add((a2[p],a2[i]))
adj=collections.defaultdict(list)
for x,y in qe: adj[x].append(y)
col={}; cyc=False
for s in set(a2):
    if col.get(s): continue
    st=[(s,iter(adj[s]))]; col[s]=1
    while st:
        u,it=st[-1]; nx=None
        for v in it:
            c=col.get(v,0)
            if c==0: nx=v; break
            if c==1: cyc=True
        if nx is not None: col[nx]=1; st.append((nx,iter(adj[nx])))
        else: col[u]=2; st.pop()
print(f"  quotient after merge: {'CYCLIC' if cyc else 'acyclic'}")

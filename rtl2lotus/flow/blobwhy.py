#!/usr/bin/env python3
"""Explain a blob: which memories bind it, and what splitting them could buy.

blobcheck.py says HOW BIG the largest co-location group is.  This says WHY.
For the largest component it lists the PARTIAL-passed nets that hold it
together (a net unions its writer with every reader), then greedily removes
the highest-fanin ones and re-runs the union-find.  Removing a net entirely is
the UPPER BOUND on what any emitter-side split of that memory could achieve,
so if the blob does not fall here, no amount of slicing will fix it.

usage: blobwhy.py <prefix>.h <prefix>_sim.h [topK]
"""
import re, sys, collections

h_path, sim_path = sys.argv[1], sys.argv[2]
TOPK = int(sys.argv[3]) if len(sys.argv) > 3 else 12
h = open(h_path, errors='ignore').read()
sim = open(sim_path, errors='ignore').read()

RK = {'uint8_t':1,'uint16_t':1,'uint32_t':1,'unsigned long long':2,'uint64_t':2}
def cost(ty, acc):
    if acc != 'FULL': return 1
    m = re.match(r'W<(\d+)>', ty)
    return int(m.group(1)) if m else RK.get(ty, 1)

hdr = re.compile(r'TASK\s+(\w+)\(([^{]*?)\)\s*\{', re.S)
arg = re.compile(r'ARG\(\s*(\w+)\s*,\s*(\w+)\s*,\s*([^)]*?)\s*\)\s*a\d+')
sig = {}
for m in hdr.finditer(h):
    sig[m.group(1)] = [(d, a, cost(t.strip(), a)) for d, a, t in arg.findall(m.group(2))]

call = re.compile(r'\b(\w+_f\d+)\(([^;]*)\);')
writer, readers, inst_regs = {}, collections.defaultdict(list), {}
nparent = {}
for i, m in enumerate(call.finditer(sim)):
    fn = m.group(1)
    if fn not in sig: continue
    nets = [a.strip() for a in m.group(2).split(',')]
    nparent[i] = i
    inst_regs[i] = sum(c for _d, _a, c in sig[fn])
    for (d, a, _c), net in zip(sig[fn], nets):
        if a == 'FULL': continue
        if d == 'OUT': writer[net] = i
        else:          readers[net].append(i)

def run(skip):
    par = dict(nparent)
    def find(x):
        while par[x] != x: par[x] = par[par[x]]; x = par[x]
        return x
    for net, w in writer.items():
        if net in skip: continue
        for r in readers.get(net, ()):
            ra, rb = find(w), find(r)
            if ra != rb: par[ra] = rb
    comp = collections.defaultdict(list)
    for i in par: comp[find(i)].append(i)
    best = max(comp.values(), key=len)
    return best, sum(inst_regs[x] for x in best)

best, words = run(set())
member = set(best)
print(f"largest blob: {len(best):,} tasks / {words:,} words\n")

# nets that actually bind THIS component
bind = []
for net, w in writer.items():
    if w in member:
        n = sum(1 for r in readers.get(net, ()) if r in member)
        if n: bind.append((n + 1, net))
bind.sort(reverse=True)
print(f"binding nets inside the blob (writer + readers), top {TOPK}:")
for n, net in bind[:TOPK]:
    print(f"  {n:6,d} tasks   {net[:112]}")
print(f"  ... {len(bind):,} binding nets in total\n")

# upper bound on what splitting the worst offenders could buy
print("if the top-N binding nets were split perfectly (upper bound):")
skip = set()
for k, (n, net) in enumerate(bind[:TOPK], 1):
    skip.add(net)
    b, w = run(skip)
    print(f"  remove top {k:2d}  ->  blob {len(b):8,d} tasks / {w:9,d} words")

#!/usr/bin/env python3
"""Compute Lotus co-location groups ("blobs") straight from an emitted design.

Mirrors lotus_exec's rule: a variable passed with ACCESS=PARTIAL is marked
is_mem, and every such variable unions its writer with all of its readers onto
one tile.  Running it here means the required TILE SIZE is known from the C++
alone -- no generator run, no partitioner, no build.

usage: blobcheck.py <prefix>.h <prefix>_sim.h
"""
import re, sys, collections

h_path, sim_path = sys.argv[1], sys.argv[2]
h = open(h_path, errors='ignore').read()
sim = open(sim_path, errors='ignore').read()

RK = {'uint8_t':1,'uint16_t':1,'uint32_t':1,'unsigned long long':2,'uint64_t':2}
def cost(ty, acc):
    if acc != 'FULL': return 1
    m = re.match(r'W<(\d+)>', ty)
    return int(m.group(1)) if m else RK.get(ty, 1)

# signature of every task function: per-arg (direction, access, regcost)
hdr = re.compile(r'TASK\s+(\w+)\(([^{]*?)\)\s*\{', re.S)
arg = re.compile(r'ARG\(\s*(\w+)\s*,\s*(\w+)\s*,\s*([^)]*?)\s*\)\s*a\d+')
sig = {}
for m in hdr.finditer(h):
    sig[m.group(1)] = [(d, a, cost(t.strip(), a)) for d, a, t in arg.findall(m.group(2))]

# call sites give the real nets; one call = one task INSTANCE
call = re.compile(r'\b(\w+_f\d+)\(([^;]*)\);')
parent = {}
def find(x):
    while parent.get(x, x) != x: parent[x] = parent[parent[x]]; x = parent[x]
    return x
def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb: parent[ra] = rb

writer, readers = {}, collections.defaultdict(list)
inst_regs = {}
for i, m in enumerate(call.finditer(sim)):
    fn = m.group(1)
    if fn not in sig: continue
    nets = [a.strip() for a in m.group(2).split(',')]
    parent.setdefault(i, i)
    inst_regs[i] = sum(c for _d, _a, c in sig[fn])
    for (d, a, _c), net in zip(sig[fn], nets):
        if a == 'FULL': continue            # only PARTIAL args force co-location
        if d == 'OUT': writer[net] = i
        else:          readers[net].append(i)

for net, w in writer.items():
    for r in readers.get(net, ()): union(w, r)

comp = collections.defaultdict(list)
for i in parent: comp[find(i)].append(i)
sizes = sorted(((len(v), sum(inst_regs[x] for x in v)) for v in comp.values()), reverse=True)
tot_tasks = len(parent); tot_regs = sum(inst_regs.values())
print(f"  tasks {tot_tasks:>9,}  arg words {tot_regs:>11,}  components {len(sizes):>9,}")
print(f"  largest blob: {sizes[0][0]:>7,} tasks / {sizes[0][1]:>8,} words"
      f"   top5 {[s[0] for s in sizes[:5]]}")
for tpt, avg in ((1024,8),(2048,8),(4096,8),(8192,8),(16384,8),(32768,8)):
    ok = sizes[0][0] <= tpt and sizes[0][1] <= tpt*avg
    if ok:
        print(f"  -> smallest tile that holds it: {tpt:,} slots x {avg} args "
              f"(pool {tpt*avg:,} words)")
        break
else:
    print("  -> exceeds 32768t/8aa")

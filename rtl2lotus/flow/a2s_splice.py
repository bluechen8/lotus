#!/usr/bin/env python3
"""Selective async2sync: take ONLY the modules that actually have an
asynchronous reset from the yosys-rewritten netlist, and splice them back into
the original RTL.

Running the whole design through yosys works, but `write_verilog` always emits
memory writes one bit at a time (`ram[addr][7:7] <= d[7]`) regardless of pass
order -- that is the Verilog backend, not the enable structure.  On rocket21-1c
the async resets live in 12 modules totalling ~4.9k of 193k lines, and NONE of
them contains a memory, so the splice keeps every memory in its original
word-level form.

    a2s_splice.py <original.v> <yosys_rewritten.v> <out.v>
"""
import re, sys

orig_p, sync_p, out_p = sys.argv[1:4]
orig = open(orig_p, errors='replace').read()
sync = open(sync_p, errors='replace').read()

def modules(text):
    return {m.group(1): m for m in
            re.finditer(r'^module (\w+)\s*\(.*?^endmodule', text, re.S | re.M)}

om, sm = modules(orig), modules(sync)
targets = [n for n, m in om.items()
           if re.search(r'posedge\s+\w+\s+or\s+posedge', m.group(0))]

out, cursor, done, skipped = [], 0, [], []
for n in sorted(targets, key=lambda n: om[n].start()):
    if n not in sm:
        skipped.append((n, 'not in rewritten netlist')); continue
    body = sm[n].group(0)
    if re.search(r'\\\$paramod', body):
        skipped.append((n, 'references a $paramod module')); continue
    if re.search(r'^  reg\s*(\[[^\]]*\])?\s*\w+\s*\[', body, re.M):
        skipped.append((n, 'contains a memory')); continue
    out.append(orig[cursor:om[n].start()]); out.append(body)
    cursor = om[n].end(); done.append(n)
out.append(orig[cursor:])
open(out_p, 'w').write(''.join(out))

left = len(re.findall(r'posedge\s+\w+\s+or\s+posedge', ''.join(out)))
print(f"modules with async resets : {len(targets)}")
print(f"spliced from yosys        : {len(done)}")
for n in done: print(f"    {n}")
for n, why in skipped: print(f"    SKIPPED {n}: {why}")
print(f"async resets remaining    : {left}")
print(f"wrote {out_p}")

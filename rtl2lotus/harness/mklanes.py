#!/usr/bin/env python3
"""Split a flat memory image into the 8 byte-lane hex files axi_mem.v expects.

    mklanes.py <prog.bin> <outdir> [logdepth]

logdepth must match axi_mem's LOGDEPTH (11 = 16 KiB, 15 = 256 KiB).
Produces lane0.hex .. lane7.hex, used both by $readmemh in the Verilog model
and by vl2lotus_part.py --mem-init for the Lotus build, so the two agree.
"""
import sys, os
bin_path, outdir = sys.argv[1], sys.argv[2]
logdepth = int(sys.argv[3]) if len(sys.argv) > 3 else 15
DEPTH = 1 << logdepth
os.makedirs(outdir, exist_ok=True)
b = open(bin_path, 'rb').read()
assert len(b) <= DEPTH * 8, f"image {len(b)} bytes exceeds {DEPTH*8}"
b += b'\x00' * (DEPTH * 8 - len(b))
for lane in range(8):
    with open(os.path.join(outdir, f'lane{lane}.hex'), 'w') as f:
        for w in range(DEPTH):
            f.write(f'{b[w*8+lane]:02x}\n')
print(f"{bin_path}: 8 lanes x {DEPTH:,} entries -> {outdir}")

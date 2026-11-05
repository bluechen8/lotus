#!/usr/bin/env bash
# The hart resets to 0x10040 = _hang in the bootrom (csrwi mie,0; wfi; j 1b) and
# is normally released by fesvr through the DTM.  With SimDTM stubbed out it
# sits there forever and never issues a single memory request.  Point the reset
# vector at _start (0x10000) instead, which does `li s0,0x80000000 ... jr s0`.
#   patch_reset_vector.sh <in.v> <out.v>
set -eu
sed -e "s/s2_pc <= 40'h10040;/s2_pc <= 40'h10000;/" \
    -e "s/40'h10040 : 40'h0/40'h10000 : 40'h0/" "$1" > "$2"
n=$(grep -c "40'h10000" "$2" || true)
echo "patched $n reset-vector site(s): $2"
[ "$n" -ge 1 ] || { echo "WARNING: no site patched -- check the RTL"; exit 1; }

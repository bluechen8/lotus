#!/usr/bin/env bash
# Equivalence-check generated Lotus task bodies against Verilator, per module.
set -u
S=/tmp/claude-1000/-home-ubuntu-lotus/f1d64e9a-0b1a-4865-8299-25bb2928f526/scratchpad
export PATH=/home/ubuntu/lotus/ext/verilator/bin:$PATH
export VERILATOR_ROOT=/home/ubuntu/lotus/ext/verilator
VR=$VERILATOR_ROOT
XML=${XML:-$S/xmlrocket/VTestHarness.xml}
RTL=${RTL:-/home/ubuntu/SpMV_Sim/rtl/rocket21-1c/TestHarness.v}
TAG=${TAG:-}
cd "$S"
for M in "$@"; do
  L=$S/val/$M$TAG.log; mkdir -p "$S/val"
  (
    if [ -n "${WHOLE:-}" ]; then cp "$RTL" "val/$M$TAG.v"; else
      python3 extract_mod.py "$M" "val/$M$TAG.v" || { echo "EXTRACT FAIL"; exit 1; }; fi
    python3 vl2lotus2.py "$XML" "$M" "gen/$M$TAG" || { echo "EMIT FAIL"; exit 1; }
    python3 mk_tb.py "$XML" "$M" "gen/$M$TAG" "val/tb_$M$TAG.cpp" || { echo "TB FAIL"; exit 1; }
    rm -rf "val/obj_$M$TAG"
    verilator --cc "val/$M$TAG.v" "$S/stubs.v" --top-module "$M" --Mdir "val/obj_$M$TAG" -Wno-fatal \
        -DSYNTHESIS --x-assign 0 --x-initial 0 --unroll-count 20000 || { echo "VERILATE FAIL"; exit 1; }
    make -C "val/obj_$M$TAG" -f "V$M.mk" -j8 >/dev/null || { echo "VBUILD FAIL"; exit 1; }
    g++ -std=c++20 -O1 -I. -Igen -I"val/obj_$M$TAG" -I$VR/include -I$VR/include/vltstd \
        -I/home/ubuntu/lotus/benchmarks/lib "val/tb_$M$TAG.cpp" $VR/include/verilated.cpp \
        "val/obj_$M$TAG/V$M"__ALL.a -o "val/tb_$M$TAG" || { echo "CXX FAIL"; exit 1; }
    for seed in 1 2 3; do "./val/tb_$M$TAG" $seed 20000; done
  ) > "$L" 2>&1
  printf '%-40s %s\n' "$M" "$(grep -hE 'PASS|FAIL' "$L" | tail -3 | tr '\n' ' ')"
done

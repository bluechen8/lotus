#!/usr/bin/env bash
# Equivalence-check the PARTITIONED design (vl2lotus_part.py output, via its
# generated reference executor <prefix>_sim.h) against Verilator.
set -u
S=/tmp/claude-1000/-home-ubuntu-lotus/f1d64e9a-0b1a-4865-8299-25bb2928f526/scratchpad
export VERILATOR_ROOT=/home/ubuntu/lotus/ext/verilator
export PATH=$VERILATOR_ROOT/bin:$PATH
VR=$VERILATOR_ROOT
TOP=${TOP:-ExampleRocketSystem}
PREFIX=${PREFIX:-/home/ubuntu/lotus/benchmarks/ers/ers}
XML=${XML:-$S/out_rocket/.work/xml/VTestHarness.xml}
RTL=${RTL:-$S/out_rocket/.work/TestHarness_a2s.v}
CYC=${CYC:-20000}
cd "$S"; mkdir -p valp
python3 mk_tb.py "$XML" "$TOP" "$PREFIX" "valp/tb_$TOP.cpp" || exit 1
if [ ! -f "valp/obj_$TOP/V$TOP"__ALL.a ]; then
  verilator --cc "$RTL" "$S/stubs.v" --top-module "$TOP" --Mdir "valp/obj_$TOP" -Wno-fatal \
      -DSYNTHESIS --x-assign 0 --x-initial 0 --unroll-count 20000 || exit 1
  make -C "valp/obj_$TOP" -f "V$TOP.mk" -j16 >/dev/null || exit 1
fi
g++ -std=c++20 -O1 -I. -I"$(dirname "$PREFIX")" -I"valp/obj_$TOP" -I$VR/include -I$VR/include/vltstd \
    -I/home/ubuntu/lotus/benchmarks/lib "valp/tb_$TOP.cpp" $VR/include/verilated.cpp \
    "valp/obj_$TOP/V$TOP"__ALL.a -o "valp/tb_$TOP" || exit 1
for seed in 1 2 3; do "./valp/tb_$TOP" $seed $CYC; done

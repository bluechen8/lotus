#!/usr/bin/env bash
set -euo pipefail
D=/home/ubuntu/lotus/rtl2lotus; W=/tmp/claude-1000/-home-ubuntu-lotus/f1d64e9a-0b1a-4865-8299-25bb2928f526/scratchpad/r8work
export PATH=/home/ubuntu/tools/shim:$PATH
export VERILATOR_ROOT=/home/ubuntu/lotus/ext/verilator; export PATH=$VERILATOR_ROOT/bin:$PATH
cd $D/flow
echo "== reset vector =="
$D/harness/patch_reset_vector.sh $W/.work/TestHarness_a2s.v $W/TestHarness_boot.v
echo "== AXI wrapper =="
verilator --xml-only --top-module ExampleRocketSystem -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml0 $W/TestHarness_boot.v $D/validate/stubs.v
python3 $D/harness/mk_wrapper.py $W/xml0/VExampleRocketSystem.xml $W/ers_mem_top.v ers_mem_top
verilator --xml-only --top-module ers_mem_top -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml $W/TestHarness_boot.v $D/validate/stubs.v $D/harness/axi_mem.v $W/ers_mem_top.v
echo "== workload =="
/home/ubuntu/lotus/ext/riscv_toolchain/bin/riscv32-unknown-elf-objcopy -O binary \
  /home/ubuntu/SpMV_Sim/benchmarks/towers.riscv $W/towers.bin
python3 $D/harness/mklanes.py $W/towers.bin $W/lanes 15
echo "== emit =="
mkdir -p /home/ubuntu/lotus/benchmarks/ers8
MI=$(for i in 0 1 2 3 4 5 6 7; do printf "dram__mem%d=$W/lanes/lane%d.hex," $i $i; done | sed 's/,$//')
PYTHONHASHSEED=0 DEDUP=1 XCYCLE=1 FOLIMIT=24 FOGROUP=14 FOPACKREC=32 PARTIAL_WIDE=1 DEPTH_DIAG=1 \
python3 $D/flow/vl2lotus_part.py $W/xml/Vers_mem_top.xml ers_mem_top \
        /home/ubuntu/lotus/benchmarks/ers8/ers8 \
        --cost=regs --max-args=14 --groups=200000 --reset=8 --mem-init="$MI"
cp $D/flow/wide.h /home/ubuntu/lotus/benchmarks/ers8/
echo "== DONE =="

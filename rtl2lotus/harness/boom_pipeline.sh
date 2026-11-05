#!/usr/bin/env bash
set -euo pipefail
D=/home/ubuntu/lotus/rtl2lotus
W=/home/ubuntu/boomwork; mkdir -p $W
export PATH=/home/ubuntu/tools/shim:$PATH
R=/home/ubuntu/SpMV_Sim/rtl/largeboom-1c/TestHarness.v
echo "== 1 front end =="
$D/flow/build_lotus.sh $R TestHarness $W $D/validate/stubs.v || true
echo "== 2 reset vector =="
$D/harness/patch_reset_vector.sh $W/.work/TestHarness_a2s.v $W/TestHarness_boot.v
echo "== 3 AXI wrapper =="
export VERILATOR_ROOT=/home/ubuntu/lotus/ext/verilator; export PATH=$VERILATOR_ROOT/bin:$PATH
verilator --xml-only --top-module ExampleRocketSystem -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml0 $W/TestHarness_boot.v $D/validate/stubs.v
python3 $D/harness/mk_wrapper.py $W/xml0/VExampleRocketSystem.xml $W/boom_mem_top.v boom_mem_top
verilator --xml-only --top-module boom_mem_top -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml $W/TestHarness_boot.v $D/validate/stubs.v $D/harness/axi_mem.v $W/boom_mem_top.v
echo "== 4 workload image =="
riscv64-unknown-elf-objcopy -O binary /home/ubuntu/SpMV_Sim/benchmarks/towers.riscv $W/towers.bin
python3 $D/harness/mklanes.py $W/towers.bin $W/lanes 15
echo "== 5 emit (groups=0, dedup on) =="
MI=$(for i in 0 1 2 3 4 5 6 7; do printf "dram__mem%d=$W/lanes/lane%d.hex," $i $i; done | sed 's/,$//')
DEDUP=1 XCYCLE=1 FOLIMIT=24 FOGROUP=14 FOPACKREC=32 PARTIAL_WIDE=1 \
python3 $D/flow/vl2lotus_part.py $W/xml/Vboom_mem_top.xml boom_mem_top \
        /home/ubuntu/lotus/benchmarks/boom/boom \
        --cost=regs --max-args=14 --groups=0 --reset=8 --slice-mem=regfile --mem-init="$MI"
cp $D/flow/wide.h /home/ubuntu/lotus/benchmarks/boom/
echo "== DONE =="

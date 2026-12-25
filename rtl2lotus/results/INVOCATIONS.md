# Exact invocations behind each measured number

Common env for the emitter: `LEVELPACK=0` (the greedy packer; no longer the default) and
`XCYCLE=1 PARTIAL_WIDE=1` (boom only for the latter).
`--groups` is gone from the emitter: every task is now its own part group, which is
what `--groups=<task count>` or more gave.  The smaller values below are history.
Common scons env: `PYTHONHASHSEED=0 PATOH_SEED=1`, objcopy shim on PATH.

## rocket21-1c + towers  (6,411 / 4,927 cyc/design-cycle)
emitter:  FOLIMIT=24 FOGROUP=8 --cost=regs --max-args=14 --groups=2000 --reset=8
          top = ers_mem_top, 256 KiB axi_mem, towers.riscv
build:    scons build/serial68t4c/ers__1u_nc.vl --cfg=serial --tiles=68 --coresPerTile=4
measure:  LOTUS_SIM_HEARTBEATS=600   (captures at 100 and 945 used for the fit)
partition: 6,461 tasks, mean 5.x regs, 66/68 tiles

## largeboom-1c + towers, 1 FPGA  (66,469 / 64,287)
emitter:  FOLIMIT=24 FOGROUP=8 --cost=regs --max-args=14 --groups=6000 --reset=8
          top = boom_mem_top, 256 KiB axi_mem, towers.riscv
build:    scons build/serial68t4c/boom__1u_nc.vl --cfg=serial --tiles=68 --coresPerTile=4
partition: 71,506 tasks, mean 5.1 regs, median 2, max 18, 68/68 tiles
          max tasks/tile 1,671 (cap 2,048); max regs/tile 2,423 (budget 8,192)
fit:      captures (4, 320183) and (167, 11154615)

## largeboom-1c + towers, 2 FPGAs  (54,157)
same emitter output; build adds --devices=2 -> build/serial2d68t4c/
fit:      captures (20, 1087419) and (70, 3795259)

## ntt512  (266 coarsened / 298 plain)
build:    scons build/serial68t4c/ntt512__1u_yc.vl --nttSize=512 --enableCoarsening
          scons build/serial68t4c/ntt512__1u_nc.vl --nttSize=512
fit:      coarsened (30, 21128) and (1200, 332905); plain (36, 20117) and (600, 187917)
note:     the coarsened run reports 1200 heartbeats for a 600 stop condition --
          a coarsened task spans several design cycles.

## Verilator single-thread baselines (same host)
ntt512        2,000,000 cycles in 44.0 s -> 45.4 kHz   (rtl/ntt512/TestHarness.v)
rocket21-1c     200,000 cycles in  2.2 s -> 90.4 kHz   (ers_mem_top + towers)
largeboom-1c    200,000 cycles in 15.9 s -> 12.6 kHz   (boom_mem_top + towers)

## Real prototype config (`fast`) -- the numbers that correspond to the paper's FPGA

Front end is unchanged (README steps 1-4).  Emit now needs SINGLETON part groups
and dedup.  `LEVELPACK=0` selects the greedy packer these results were measured
with; it is no longer the default:

```bash
LEVELPACK=0 PYTHONHASHSEED=0 DEDUP=1 XCYCLE=1 FOLIMIT=24 FOGROUP=14 FOPACKREC=32 PARTIAL_WIDE=1 \
python3 $D/flow/vl2lotus_part.py $W/xml/Vboom_mem_top.xml boom_mem_top \
        /home/ubuntu/lotus/benchmarks/boom/boom \
        --cost=regs --max-args=14 --groups=29720 --reset=8 --slice-mem=regfile --mem-init="$MI"
```
`--groups` must be >= the task count (singletons).  `--groups=0` means ONE group
holding every task and unions the whole design into a single supernode.

### largeboom-1c, 2 FPGAs, shipped prototype config
```bash
scons build/fast2d/boom__1u_nc.vl --cfg=fast --devices=2 -j24
```
600 heartbeats: df 55,543 cyc/design-cycle (7.20 kHz), se 55,051 (7.27 kHz)

### largeboom-1c, 1 FPGA, rebalanced (L2 traded for argument memory)
```bash
scons build/fast64l2KB8aa/boom__1u_nc.vl --cfg=fast --l2CacheSizeKb=64 --avgArgsPerTask=8 -j24
```

### rocket21-8c, 1 FPGA, same rebalanced config
```bash
# harness/r8_pipeline.sh does reset-vector + ers_mem_top wrapper + lanes + emit
scons build/fast64l2KB8aa/ers8__1u_nc.vl --cfg=fast --l2CacheSizeKb=64 --avgArgsPerTask=8 -j24
```
Needs the `ers8` BuildLotusBenchmark registration in benchmarks/SConscript.

### Verilator baselines (same host, -O3, 200,000 cycles)
```
rocket21-1c   90.4 kHz
rocket21-8c   11.0 kHz   (200,000 cycles in 18.12 s)
largeboom-1c  12.6 kHz
```

### bsc and PATH
`bsc` is NOT on the default PATH: /home/ubuntu/tools/bsc-2024.01-ubuntu-24.04/bin
`objcopy` shim: /home/ubuntu/tools/shim  (RV32 objcopy handles the RV64 ELF fine)

# Real prototype hardware, instruction reuse, and multicore scaling

Everything measured before this round ran on `--cfg=serial --tiles=68 --coresPerTile=4`,
which has 2x the task slots, 2x the argument memory and 4x the L2 of the shipped
prototype and almost certainly does not fit a U55C.  The `fast` config IS the
prototype (Table I: 68 tiles, 4 cores/tile, 1024 tasks/tile, 128 KB L2, 4096
args/tile).  These are the first numbers on hardware that corresponds to the paper.

## Two emitter fixes were required to fit at all

1. **Singleton part groups.**  `--groups=6000` created a 995-task supernode that
   no tile count could split, needing 4,874 argument registers against 4,096.
   Cause: `contract_with_supernodes` rule 1 unions every task in a part group and
   rule 3 unions every task touching a memory -- so a part group holding tasks
   from two memory clusters merges them, cascading.  NOT an indivisible memory
   cluster (largest is 25 tasks) and NOT rule 4's 40-byte force-union (max pair
   traffic is 32 bytes, so it never fires).  `--groups=0` is WRONG: it means one
   group containing everything, which unions all 29,720 tasks.  Use
   `--groups=<task count>` for singletons.  Result: max supernode 995 -> 145,
   tasks/tile max 995 -> 344.

2. **Instruction reuse (`DEDUP=1`, default on).**  One C++ function per distinct
   task shape instead of one per task.  Arguments renamed to positional slots,
   locals to L0..Ln, constants kept inline, type names untouched so tasks over
   different memories stay apart.  2.66x on largeboom, 1.50x on rocket-1c,
   **5.33x on rocket-8c**.  boom.h 112 MB -> 9.3 MB.  Validated bit-exact,
   3 seeds x 20,000 cycles vs Verilator.
   Constants-as-arguments (the paper's method) would give 4.35x but costs +92%
   arguments -- unaffordable here.  That asymmetry is the point: DSL tasks have
   few constants, a Verilator netlist is mostly constants.

## Rebalanced config: largeboom-1c fits ONE FPGA

Counters showed the L2 is nearly idle: 0.07% miss rate, 0.025% stall, 26 KB of
code per tile against 128 KB.  The paper sanctions the trade ("allocates more
memory to task units and less to caches").  `--l2CacheSizeKb=64
--avgArgsPerTask=8` gives 8192 args/tile; per Table II the L2 and task unit are
both 4 URAM/tile, so halving one to double the other is ~resource neutral.

| config | FPGAs | fits | rate |
|---|---|---|---|
| fast, as shipped | 1 | NO (4874 vs 4096 args) | - |
| fast, as shipped | 2 | yes | 7.27 kHz |
| fast + L2 64KB + args 8192 | 1 | **yes** | 7.41 kHz |

## Why largeboom-1c is slow: depth, not throughput

Core cycle breakdown (perf counters, 272 cores): **91.9% idle**, 4.6% issue,
2.3% icache stall, 0.2% dcache, 0.0% L2.  Cores are starved, not stalled.

    critical path  : 456 task hops (608 gate levels)
    per hop        : 119 cycles for 24.7 instructions of work (21% efficiency)
    work bound     : 733,401 instr / 272 cores = 2,696 cycles
    depth bound    : 456 x 24.7            = 11,249 cycles
    measured                               = 54,390 cycles

ASAP width: mean 65 tasks, median 14, against 272 cores -- only 4% of levels have
>=272 runnable tasks.  Utilisation ceiling 24% @272 cores even with zero latency.

Critical-path tasks hold 12.7 of 15 registers (40% at the cap) vs 10.0 overall,
so the depth is bound by the 15-register ABI, not by our packer.

**Chain-aware packing: MEASURED NEGATIVE.**  Reordering units to follow
dependence chains made depth WORSE -- rocket 109 -> 198, boom 387 -> 848.  The
premise was wrong: rocket already achieves 4.86 nodes/task along its critical
path.  Kept behind `CHAINPACK=1`, default off.

## Multicore scaling: the crossover

Lotus's cost tracks dependence DEPTH; Verilator's tracks total WORK.  Adding
cores widens the graph without deepening it.

| design | task depth | reuse | Lotus | Verilator 1t | ratio |
|---|---|---|---|---|---|
| rocket21-1c | 109 | 1.50x | 62.4 kHz | 90.4 kHz | 0.69x |
| rocket21-8c | **98** | **5.33x** | 23.3 kHz (sel) | 11.0 kHz | **2.12x** |
| largeboom-1c | 456 | 2.66x | 7.41 kHz | 12.6 kHz | 0.59x |

1c -> 8c: Verilator slows 8.2x, Lotus only 2.7x.  The critical path got SHORTER
(109 -> 98) while work grew 5x.  Selective execution also starts paying on
multicore: 1.20x on 8c vs ~1.0x on every single-core configuration (the paper
sees 2.31x on Multicore vs 1.08x on Cores).

Caveat: cycles/design-cycle still rose 6,411 -> 17,177 because 5x the tasks
contend for the same 68 tiles, so per-hop latency grows even though depth does
not.  A flat-cycles prediction (~6x) was optimistic.

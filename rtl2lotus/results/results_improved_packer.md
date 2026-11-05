# largeboom-1c + towers: improved packer vs greedy packer

Stock hardware (avgArgsPerTask=4, tasksPerTile=2048, maxArgsPerTask=15,
68 tiles x 4 cores, 1 device). 400 MHz assumed. Rate = (c2-c1)/(h2-h1)
over heartbeat captures from 6 to 600, so startup drops out.

## Result

| packer | tasks | mean regs | max regs | cyc/design-cycle | kHz |
|---|---|---|---|---|---|
| greedy (cones, flops alone)   | 71,506 | 5.1 | 18 | 66,469 | 6.02 |
| improved                      | 52,251 | 6.3 | 15 | **56,325** | **7.10** |

dataflow  1.18x faster;  selective 64,287 -> 55,907 (1.15x)
selective speedup within the improved build: 1.007x (was 1.034x)

## The task-count proxy does NOT hold across a packer change

    task count   71,506 -> 52,251  = 1.37x fewer
    predicted                        48,570 cyc/design-cycle
    actual                           56,325 cyc/design-cycle   -> only 1.18x

Fewer tasks bought ~60% of what the proxy predicted. Fatter tasks do more work
per dispatch, so per-task cost rose and ate the rest. Cost tracks task count
near-linearly ACROSS DESIGNS (largeboom is 10.4x rocket's cycles for 11.1x its
tasks) but only sub-linearly across a change to the packer. Earlier projections
in this work that assumed linearity were therefore optimistic.

## What the improved packer changes

1. Two accumulators, one per node kind. Lotus forbids mixing combinational nets
   with register/memory updates in one task. With a single accumulator the
   interleaved unit order tripped that check almost every step, so all 15,063
   flops ended up alone in 2-register tasks.
2. Fan-out buffers sized for what a buffer can legally do. A buffer task has one
   output so it may feed up to 62 consumers; FOGROUP was 8. Buffers were 59% of
   all tasks.
3. slice_wide_mems (--slice-mem=regfile): BOOM's 4-port integer register file is
   one task of 18 registers, over the cap of 15, and no expression splitting
   helps -- it is a multi-port memory write. Splitting the 64-bit memory AND
   each port's 64-bit data into 32-bit halves gives two lane tasks of
   2 + 4x(index 1 + enable 1 + half 1) = 14. This is what finally let the design
   build after seven failed attempts.

Settings: XCYCLE=1 FOLIMIT=24 FOGROUP=14 PARTIAL_WIDE=1
          --cost=regs --max-args=14 --groups=6000 --reset=8 --slice-mem=regfile
Mapping:  68/68 tiles, max 1,618 tasks/tile (cap 2048),
          max 4,361 regs/tile (budget 8192), max 55 recipes/task (cap 63)
Validated bit-exact, 3 seeds x 20,000 cycles.

## largeboom-1c summary, stock hardware

| configuration | cyc/cycle | kHz | vs verilator 1t (12.6 kHz) |
|---|---|---|---|
| greedy packer, 1 FPGA   | 66,469 | 6.02 | 0.48x |
| improved packer, 1 FPGA | 56,325 | 7.10 | 0.57x |
| greedy packer, 2 FPGAs  | 54,157 | 7.39 | 0.59x |

The improved packer on ONE FPGA nearly matches what doubling the hardware
achieved with the old one (56,325 vs 54,157).

## Ceiling on stock hardware

FOGROUP is bounded by RECIPES_PER_TASK=63, a BSV define:
    FOGROUP  8 -> 48 recipes, ~61,700 tasks   legal
    FOGROUP 14 -> 55 recipes,  52,251 tasks   legal   <- used here
    FOGROUP 24 -> 118 recipes, 46,460 tasks   ILLEGAL
    FOGROUP 50 -> 166 recipes, 39,654 tasks   ILLEGAL
So ~52k tasks is close to the floor without raising maxOutEdgesPerTask, which
would mean a different machine.

---

# Follow-up: packing the fan-out buffers

`add_fanout_buffers` ran AFTER `partition()`, so every buffer was appended as its
own one-node task and never saw the packer: 27,108 of 52,251 tasks (52%) were
single 2-register copies. Packing them under BOTH budgets (registers, and the
per-task recipe count) gives:

| packer | tasks | mean regs | cyc/design-cycle | kHz |
|---|---|---|---|---|
| greedy baseline    | 71,506 |  5.1 | 66,469 | 6.02 |
| improved packer    | 52,251 |  6.3 | 56,325 | 7.10 |
| + packed buffers   | 29,730 | 10.3 | **54,483** | **7.34** |

selective 53,259 (1.023x within this build). 8 capture points, per-interval
rates alternate 52,089 / 56,429 -- dead linear.

## The task-count proxy breaks down

| step | task ratio | speed ratio | realised |
|---|---|---|---|
| baseline -> improved | 1.37x | 1.18x | 60% |
| improved -> packed   | 1.76x | 1.03x | ~4%  |
| cumulative           | 2.41x | 1.22x | 16%  |

Each round of packing recovers less. Cost tracks task count near-linearly ACROSS
DESIGNS but not across packer changes on one design: at ~440 tasks/tile the
tiles already spend their time waiting on each other, so removing dispatch
overhead barely helps. Three independent signals agree that largeboom is
dependence-bound, not throughput-bound:

  - 2 FPGAs buy 1.23x, not 2x (and only 1.02x once the packer is fixed --
    see the addendum at the end of this file)
  - selective execution ~1.0x on every configuration measured
  - 2.41x fewer tasks buys 1.22x

## Conclusion: the packer is finished

Mean 10.3 of 15 registers, against the 10.8 that the mt-KaHyPar study identified
as the practical ceiling. Max 15 regs/task (cap 15), 55 recipes (cap 63),
68/68 tiles. Validated bit-exact, 3 seeds x 20,000 cycles.

Further granularity work has a measured ceiling of a few percent. The remaining
gap to hand-written NTT (266 cyc/design-cycle) is not a packing problem.

Settings: XCYCLE=1 FOLIMIT=24 FOGROUP=14 FOPACKREC=32 PARTIAL_WIDE=1
          --cost=regs --max-args=14 --groups=6000 --reset=8 --slice-mem=regfile

---

# Addendum: 2 FPGAs with the packed-buffer design (29,730 tasks)

Question: with the packer improved from 71,506 to 29,730 tasks, does a second
FPGA still help?

Build `serial2d68t4c` (2 boards x 68 tiles = 136 tiles), same source, same
settings, same towers workload. Confirmed 2-FPGA: writes issued to FPGA 0 and
FPGA 1, 136 `Registering scope and tasks` lines, globalTileId 0..195.

| tasks | FPGAs | tiles | tasks/tile | mode | cyc/design-cycle | rate |
|---|---|---|---|---|---|---|
| 71,506 (old packer)  | 1 | 68  | 1,052 | dataflow  | 66,469 | 6.02 kHz |
| 71,506 (old packer)  | 2 | 136 | 526   | dataflow  | 54,157 | 7.39 kHz |
| 29,730 (new packer)  | 1 | 68  | 437   | dataflow  | 54,390 | 7.35 kHz |
| 29,730 (new packer)  | 2 | 136 | 219   | dataflow  | 53,095 | 7.53 kHz |
| 29,730 (new packer)  | 2 | 136 | 219   | selective | 53,095 | 7.53 kHz |

## Scaling from the second FPGA

| packer | 1 FPGA | 2 FPGAs | scaling |
|---|---|---|---|
| old (71,506 tasks) | 66,469 | 54,157 | 1.23x |
| new (29,730 tasks) | 54,390 | 53,095 | **1.02x** |

The second FPGA has gone from worth 1.23x to worth nothing.

This is the cleanest evidence yet that largeboom-1c on Lotus is
dependence-bound rather than throughput-bound. The old packer's 1.23x was not
the design exploiting more hardware; it was the extra tiles absorbing the
dispatch overhead of 71,506 over-fine tasks (1,052 per tile). Once the packer
removed that overhead on a single FPGA, doubling the tile count found nothing
left to absorb. Two different ways of spending hardware -- better packing, or
more boards -- reach the same ~54,000 cycles/design-cycle floor and then stop.

Both routes converge on ~7.4 kHz, which is 0.58-0.60x stock Verilator on one
host thread (12.6 kHz). Note that 2 FPGAs is roughly 2x the hardware cost for
2% more performance.

Selective execution on 2 FPGAs measured byte-identical cycle deltas to
dataflow (2,707,840 cycles over 51 heartbeats in both), i.e. exactly 1.00x --
consistent with the ~1.0x it showed in every other largeboom configuration.

## Measurement caveat

The 2-FPGA window is 51 heartbeats (1,081,343 -> 3,789,183 cycles) against 249
for the 1-FPGA baseline. Consecutive-capture slopes within that window are
52,074 and 54,157, so the honest reading is "2 FPGAs is within noise of 1
FPGA, scaling 1.00-1.04x", not a precise 1.02x. The qualitative conclusion is
unaffected: the second board is not buying a speedup.

Raw captures:
```
2 FPGA dataflow : HEARTBEATS=19 Cycles=1081343 / =45 2435263 / =70 3789183
2 FPGA selective: HEARTBEATS=20 Cycles=1090357 / =46 2444277 / =71 3798197
1 FPGA dataflow : HEARTBEATS=6  Cycles=342887  ... =255 13885927
1 FPGA selective: HEARTBEATS=6  Cycles=367307  ... =260 13910347
```

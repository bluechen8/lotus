# largeboom-1c on Lotus, running towers.riscv

Config serial68t4c6aa: 68 tiles, 4 cores/tile, avgArgsPerTask=6 (paper default 4).
Design: boom_mem_top = ExampleRocketSystem(BOOM) + 256 KiB AXI4 memory holding
an unmodified /home/ubuntu/SpMV_Sim/benchmarks/towers.riscv. Reset vector patched
0x10040 -> 0x10000 so the hart boots without a DTM.
Validated: 3 seeds x 20,000 cycles vs Verilator, 0 mismatches, towers executing.
Mapping: 71,506 tasks, 68/68 tiles, mean 1,052/tile, max 1,671 (cap 2,048).

## Measurements (7 capture points each, 4 -> 600 heartbeats)

| mode | cyc/design-cycle | us @400MHz | kHz | 1000 cycles |
|---|---|---|---|---|
| dataflow  | 66,387 | 165.97 | 6.03 | 166.1 ms |
| selective | 65,048 | 162.62 | 6.15 | 162.8 ms |

Selective speedup: **1.021x**  (rocket21-1c got 1.30x)

per-interval dataflow : 67045 65743 67045 65743 65531 67224   (+/-1%)
per-interval selective: 64491 64151 65111 65111 65531 65951   (+/-1%)

## Reading

- largeboom is 10.4x slower per design cycle than rocket21-1c (66,387 vs 6,411),
  against ~11x the tasks (71,506 vs 6,411). Cost tracks task count almost
  exactly, which is what the dataflow model predicts.
- Selective execution does almost nothing here (1.02x vs 1.30x on rocket). That
  is NOT explained yet. Unlike rocket, the per-interval spread is ~1% for BOTH
  modes -- on rocket selective swung 15% with program phase. Worth chasing.

## Caveats

- avgArgsPerTask=6, not the paper's 4 (PaToH balances task count, not
  registers, so one tile always ran ~1.5x hot at 4). rocket numbers were taken
  at 4, so the two are NOT directly comparable until rocket is rebuilt at 6.
- 400 MHz is the paper's assumed clock.
- Measurement window 4..600 heartbeats; towers enters .text at cycle 255, so
  roughly the last 60% of the window is program execution.

# rocket21-1c on Lotus, running an actual program

Design: `ers_mem_top` = ExampleRocketSystem + a 16 KiB AXI4 memory model
(scratchpad/mem/axi_mem.v) on mem_axi4.  Only top-level inputs are clock and
reset, so the design is closed.  Reset vector patched 0x10040 (_hang) ->
0x10000 (_start) so the hart boots without a DTM; the bootrom then jumps to
0x80000000.  Workload: bare-metal RV64, LCG pass over a 128-entry array plus a
reduction, 64 iterations, image baked into the memory via --mem-init.

Validated: 3 seeds x 20,000 cycles vs Verilator, 0 mismatches.
Program starts executing at design cycle 77 (first fetch from 0x80000000).
6,460 tasks, 364 memories, 68/68 tiles.

## Measurements (multi-point, so linearity is checkable)

dataflow (-s off)              selective (-s on)
   90 hb ->   669,941             144 hb ->   685,432
  183 hb -> 1,347,093             277 hb -> 1,362,584
  276 hb -> 2,024,245             300 hb -> 1,487,672
  300 hb -> 2,204,727

per-interval rate:                per-interval rate:
   90->183 : 7281.2                 144->277 : 5091.4
  183->276 : 7281.2                 277->300 : 5438.6
  276->300 : 7520.1

| mode | cyc/design-cycle | us @400MHz | kHz | 1000 cycles |
|---|---|---|---|---|
| dataflow  | 7,309 | 18.27 | 54.7 | 18.30 ms |
| selective | 5,143 | 12.86 | 77.8 | 12.72 ms |

**Selective-execution speedup with a real workload: 1.42x**

## How the selective number moved as the setup got honest

| setup | speedup | why it was wrong |
|---|---|---|
| all-zero state, reset never asserted | 1.79x | illegal state, core in a trap loop |
| reset asserted, no memory            | 1.33x | core stalls after the bootrom |
| reset + memory + program             | **1.42x** | core actually executes code |

The dataflow rate also rose (6,333 -> 7,309), but that is NOT a workload
effect: the design itself grew by the memory model (6,397 -> 6,460 tasks,
356 -> 364 memories).  Dataflow cost stays structural.

## Caveats

- 16 KiB DRAM window; addresses alias mod 16 KiB.  Fine for this program
  (174 B text, 1 KiB array, stack at 0x80003ff0) but not for a large binary.
- Working set fits in L1: after ~10k cycles there is no AXI traffic until the
  program ends near cycle 165k.  A memory-bound workload would look different.
- Two-point-per-mode fit over 90-300 (dataflow) and 144-300 (selective)
  heartbeats; dataflow linearity is excellent (7281.2 twice in a row).
- 400 MHz is the paper's assumed Lotus clock, not measured.

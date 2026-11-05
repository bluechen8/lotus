# ExampleRocketSystem (rocket21-1c) on Lotus — with a real reset pulse

Change: vl2lotus_part.py gained add_reset(), invoked with --reset=8. It drives
the top-level reset ports from an internal saturating cycle counter for the
first 8 cycles, matching mk_tb.py's `rst = (c < 8)` so the Lotus build follows
the trajectory that was validated against Verilator. Two ports driven:
`reset` and `debug_reset`. Everything else stays tied off.

Regenerated: 6,397 tasks (was 6,151 without reset).
Validated: 3 seeds x 20,000 cycles vs Verilator, 0 mismatches.

| setup | 5 hb | 25 hb | cyc/cycle | us @400MHz | kHz | 1000 cycles |
|---|---|---|---|---|---|---|
| no reset,   dataflow  | 42,610 | 172,997 | 6,519 | 16.30 |  61.4 | 16.32 ms |
| no reset,   selective | 24,979 |  97,750 | 3,639 |  9.10 | 109.9 |  9.11 ms |
| WITH reset, dataflow  | 41,899 | 168,561 | **6,333** | **15.83** |  63.2 | **15.86 ms** |
| WITH reset, selective | 27,377 | 122,945 | **4,778** | **11.95** |  83.7 | **11.95 ms** |

Selective-execution speedup: 1.79x (no reset, bogus) -> **1.33x** (with reset).
Dataflow rate barely moved: -2.9%, confirming it is workload-independent.

Reading: the earlier 1.79x was inflated by the degenerate all-zero trajectory,
exactly as suspected. With a legal reset the design is genuinely busier and
less of it can be skipped.

STILL NOT A REAL WORKLOAD: the core now boots from the on-chip TLROM
(s2_pc resets to 0x10040) but DRAM is external and its port (mem_axi4_0_*)
is still tied off, so the core stalls once it leaves the bootrom. A full
program needs a behavioural AXI memory model at mem_axi4.

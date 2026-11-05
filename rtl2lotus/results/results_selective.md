# ExampleRocketSystem (rocket21-1c) on Lotus — selective vs dataflow

Config `serial68t4c` (68 tiles, 4 cores/tile), 2000 part groups, 68/68 tiles used.
Selective execution is the `-s` argv flag (host/host.cpp:722); default OFF.
All 6150 of 6151 tasks carry canSkip=true (the exception is the heartbeat task).

| mode | 5 hb | 25 hb | cyc/design-cycle | us/cycle @400MHz | kHz |
|---|---|---|---|---|---|
| dataflow  (-s off) | 42,610 | 172,997 | 6,519 | 16.30 | 61.4 |
| selective (-s on)  | 24,979 |  97,750 | 3,639 |  9.10 | 109.9 |

Selective-execution speedup: **1.79x** (paper reports 2.3x gmean).
Ineffectual work eliminated: ~44%.

1000 design cycles:
  dataflow  -> 6,529,363 Lotus cycles = 16.32 ms
  selective -> 3,645,336 Lotus cycles =  9.11 ms

CAVEAT: the activity factor here is an artifact of tied-off top-level inputs
(no testbench/stimulus; the design runs free from reset). Treat 1.79x as
headroom for this mapping, not as rocket21-1c's real activity factor.

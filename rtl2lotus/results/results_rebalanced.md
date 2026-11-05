# Lotus RTL simulation of Rocket — after tile rebalancing

Hardware model: Verilated Lotus (`serial68t4c`, 68 tiles, 4 cores/tile), workload =
the design's own task graph. `Cycles` = `glob-cycleTable.cycles` at the Nth
`lotus::heartbeat()` (one heartbeat = one simulated design clock cycle).

## Raw measurements (rebalanced builds, 68/68 tiles)

| design | heartbeats | Lotus cycles |
|---|---|---|
| RocketTile | 5  | 43,757 |
| RocketTile | 60 | 424,585 |
| ExampleRocketSystem | 5  | 42,610 |
| ExampleRocketSystem | 25 | 172,997 |

## Steady state  (rate = (c2-c1)/(h2-h1))

| design | part groups | tiles used | cyc / sim-cycle | kHz @400 MHz | vs pre-rebalance |
|---|---|---|---|---|---|
| RocketTile          | 1000 | 68/68 | 6,924 | 57.8 | 1.26x (was 8,708 / 45.9 kHz) |
| ExampleRocketSystem | 2000 | 68/68 | 6,519 | 61.4 | 2.21x (was 14,416 / 27.7 kHz) |

Fixed one-time cost (intercept at h=0): ~9.1k cycles RocketTile, ~10.0k ERS.

## What the fix was

`part_groups(..., ngroups=N)` gained a fixed-group-count mode: instead of
greedily cutting whenever a group exceeded `max_group`, it places N-1 cuts at
even intervals and slides each one +/-35% of the interval to the local min-cut.
That turns the mapper's input from a few huge part groups into N even ones, so
PaToH can spread them.

| design | tiles before | max tasks/tile before | tiles after | max tasks/tile after |
|---|---|---|---|---|
| RocketTile          | 10/68 | 499   | 68/68 | 123 |
| ExampleRocketSystem | 50/68 | 1,801 | 68/68 | 271 |

Both rebalanced designs re-validated bit-exact against Verilator (PASS).

# Overnight run: boom, megaboom, radiance, rocket 1c-32c on towers

All Lotus numbers are cycles/design-cycle and cycles/s at 400 MHz, on the `fast`
(prototype) config.  Verilator figures are the user's own baselines in
/home/ubuntu/SpMV_Sim/baseline_results/perf_v5016_gcc15/ (t1 = single thread).

## Measured

| design | FPGAs | Lotus se (cyc/s) | Verilator t1 | ratio | Verilator best | ratio |
|---|---|---|---|---|---|---|
| largeboom-1c | 1 | **6,065** | 4,832 | **1.26x** | 18,666 (t8) | 0.32x |
| largeboom-8c | 8 | **3,217** | 648 | **4.96x** | 5,862 (t20) | 0.55x |
| megaboom-1c | 2 | **6,300** | 3,688 | **1.71x** | 16,128 (t8) | 0.39x |
| rocket21-1c | 1 | **58,377** | 10,405 | **5.61x** | - | - |
| rocket21-8c | 1 | 25,147 | 3,165 | 7.94x | - | - |
| rocket21-16c | 2 | 8,056 | 1,583 | 5.09x | - | - |
| rocket21-24c | 2 | 4,154 | 977 | 4.25x | - | - |
| rocket21-32c | 4 | 3,384 | 385 | 8.79x | - | - |

Bold = measured on the corrected emitter (fanout-buffer width fix, new splitter
passes off).  The rocket 8c-32c rows still carry the width bug, but their
exposure is 4-24 narrowing buffers against BOOM's 345-357, and rocket-1c moved
only -1.7% when fixed, so they are expected to be within a couple of percent.
All rocket rows were emitted at 08:33-08:37 on Oct 4, BEFORE the regressing
splitter passes merged at 11:17, so none of them carry that confound either.

`*` = the user's official baseline; 16/24/32c were measured from the prebuilt
`baseline_emulators/verilator5.016_g++15.2.0/rocket21-*/emulator_verilator_t1`
binaries (the user's exact toolchain).  Method validated by re-running 1c and 8c:
10,042 and 3,114 cyc/s vs official 10,405 and 3,165 -- within 3.5%, with cycle
counts matching exactly.

CORRECTION: an earlier note in this repo put rocket21-1c at 0.69x.  That compared
against an ad-hoc Verilator run on the STRIPPED `ers_mem_top` harness (90.4 kHz).
Against the official full-TestHarness baseline the same design is 5.72x.  The
stripped harness is ~8.7x faster to simulate for rocket (the SoC is small
relative to SimAXIMem) but only ~2.6x faster for largeboom, which is why the
error was much larger for rocket.

Against Verilator's PEAK thread count (where the user swept it) Lotus is more
modest: 2.19x at 1c and 1.78x at 8c.

## The depth story holds, and explains the ratios

| design | tasks | task depth | dedup reuse |
|---|---|---|---|
| largeboom-1c | 30,007 | 384 | 2.65x |
| largeboom-8c | 225,225 | 400 | 12.36x |
| megaboom-1c | 49,070 | 789 | 2.88x |
| megaboom-8c | 353,686 | 986 | 14.46x |
| radiance (1 cluster) | 106,509 | 597 | 5.26x |
| rocket21-1c | 4,774 | 109 | 1.50x |
| rocket21-8c | 24,418 | 132 | 5.20x |
| rocket21-16c | 46,743 | 207 | 7.60x |
| rocket21-24c | 68,641 | 211 | 9.50x |
| rocket21-32c | 91,117 | 334 | 10.30x |

rocket 1c->32c: tasks x19.1, depth x3.1, Lotus cyc/design-cycle x15.0, while
Verilator slows x27.  Max supernode tracks core count (151, 296, 564, 564,
1,117) and 32c is the first design to cross the 1,024-slot tile limit.
Selective execution holds up better than first reported (steady-state, warm-up
dropped): 1.21x, 1.21x, 1.10x, 1.16x, 1.04x across 1/8/16/24/32 cores.  It does
decay -- at 32 cores nearly everything is active every cycle -- but it never
vanishes.  largeboom-1c gets 1.04x and megaboom-1c apparently 1.00x, so the gain
tracks how much of the design is idle, not core count as such.

Lotus cost ~ depth x per-hop latency; Verilator cost ~ total work.  megaboom-1c
has 2x largeboom-1c's critical path and lands at 1.09x where largeboom gets
1.51x -- predicted 0.93x from depth alone before measuring, so the model is
if anything optimistic.  Instruction reuse rises steeply with core count (2.65x -> 12.36x)
because N identical cores are pure structural repetition.

## Four emitter BUGS found tonight, one of them a silent-correctness bug

### A. Expression port connections dropped their rename (radiance only)

`Mod.__init__` (vl2lotus2.py) pre-renders every expression-valued instance port
connection at build() time, when `em.rename` is still the IDENTITY -- so the
stored string carries the PARENT module's local, unmangled net names.
`flatten.walk()` then stored that string as an assign without re-emitting it
under the instance path's rename and without recording deps.  For `.io_in(1'h1)`
that is harmless (no names at all), which is why it survived: rocket has 121
expression ports and every BOOM XML 71-91, all pure literals.  radiance has
**6,608 ports wired to real expressions** (`.io_deq_ready(... & DoConfig)`), and
each emitted a bare `DoConfig` that no task declares -- 12,747 of radiance's
12,751 undeclared identifiers.  Worse, where a local name happened to collide
with another module's flat name it would have silently read the WRONG net.

Fixed by re-emitting the node with the instance path's rename and recording the
deps.  Proof it is inert elsewhere: rkth1 output is byte-identical before and
after, and BOOM's XMLs contain zero expression ports with a varref.

### B. Fanout buffers for register reads were declared 32 bits (ALL designs)

`add_fanout_buffers` set `F.width[b] = F.width.get(orig, 32)`.  `F.width` is
keyed by the BASE net name, but with `XCYCLE=1` -- which boom_pipeline.sh and
r8_pipeline.sh both set -- the buffered net is a register READ, `X_Qq`, which is
not a key.  So every buffer for a register silently fell back to 32 bits.

Measured on the committed artifacts, buffers declared NARROWER than their source:

| design | buffers | narrowing |
|---|---|---|
| rkth1    |  1,442 | 4 |
| boomth   | 27,094 | **345** |
| megath1  | — | 45 (header scan) |

Examples: `ldut__subsystem_cbus__atomics__cam_a_0_bits_data_Qq` is
`unsigned long long`, its buffer `..._Qq__fo511` is `uint32_t`; same for BOOM's
branch-predictor `f4_idx_Qq`.  The upper 32 bits were being dropped.

**This is a silent-correctness bug, not a cosmetic one.**  The reference
executor `<prefix>_sim.h` carries the identical truncation, and it is compared
against VERILATOR, which does not truncate -- so validation SHOULD have caught
it.  It passed 3/3 only because 20,000 cycles of `towers` never drove a value
past bit 31 on those particular nets (the cbus atomics unit plausibly never
fires at all).  That is luck, not correctness: a longer or different workload
would diverge, and the bug is a standing reason not to trust a green validation
as proof of width handling.

Fixed with a `_buf_width(F, n)` helper that strips the QS/DS suffix before
falling back.  rkth1 re-emitted with it: narrowing buffers 4 -> 0, buffer count
unchanged at 1,442, over-limit still 0, regs/task max 14.  So the fix corrects
widths without perturbing the fanout tree.

The fix pushes 2 of largeboom's 30,026 tasks to 15 registers (the emitter runs
`--max-args=14`, one under the ABI's 15, and `lotus_exec` is invoked with
`--maxArgsPerTask 15`, so 15 is legal).  The offenders are consumer tasks that
read newly-widened buffers such as `f3_predicted_target__fo16589` -- the old
32-bit lie had made them look cheaper than they were.  `FOPACKREG=12` does not
move it, confirming they are partition tasks, not packed buffer groups.  The
build accepts them: `scons ... boomthw__1u_nc.vl` exits 0.

**Gate: re-validated against Verilator, 3/3 PASS** (`TestHarness: 20000 cycles,
0 mismatches` on seeds 1/2/3, $S/val_fow.log).  Byte-identity with the old
output is deliberately NOT the gate any more -- the old output was wrong.

**Consequence for the numbers in this document:** they were produced by the
buggy emitter.  The bug affects VALUES, not structure (task count, depth and
partition are unchanged by the fix), so the performance figures should carry
over -- but they have not yet been re-measured on a corrected build, and until
they are, every ratio here is "correct modulo 345 truncated buffers that the
workload appears not to exercise".  Re-emit, re-validate and re-measure in that
order before publishing.

### C. `fold_constants` emits code that does not compile

Re-emitting rocket-1c with the emitter's current defaults produced

    if ((((((uint8_t)0x0u) && ((uint8_t)0x0u)) && (0x2u <= ((uint8_t)0x0u))) && ...

which clang rejects under the build's `-Werror=constant-logical-operand`.  The
pass substitutes literals into `&&` chains without simplifying them.  All the
committed benchmarks predate the pass, so nothing in the tree hit it.  Worked
around with `--fold-const=0` (which is also what reproduces the committed
output); the pass itself is unfixed.

Useful side effect: with `--fold-const=0` rocket-1c re-emits at exactly **4,774
tasks**, matching the committed `rkth1` task-for-task.  The "pre-existing drift"
of 4,658 vs 4,774 noted during the radiance investigation was just
`fold_constants` being on, not an unexplained emitter change.

### What the width fix costs in performance

Re-emitted, re-validated and re-measured on the corrected emitter, with the new
splitter passes and `fold_constants` OFF so the ONLY difference from the
committed benchmark is buffer width.  Rates from the per-tile epoch estimator;
68 tiles agree inside 0.3%, so these differences are real, not noise.

**rocket-1c** (`rkth1` -> `rkth1w`, 108 design cycles, Verilator 3/3 PASS):

| mode | buggy | fixed | change |
|---|---|---|---|
| default | 48,909 | 52,380 | **+7.1%** |
| `-s`    | 59,359 | 58,377 | **-1.7%** |

Structurally identical (4,774 tasks, 1,552 buffers, depth 111) with narrowing
buffers 4 -> 0.  So correctness here is essentially free: `-s`, the mode the
headline numbers use, moves 1.7%, taking rocket21-1c from 5.72x to **5.61x**.
Dataflow mode getting 7% FASTER is not explained by widening four buffers; the
likely cause is the one task that now costs 15 registers instead of 14 changing
how the packer fills tiles.  Worth noting, not worth chasing.

**largeboom-1c** (`boomth` -> `boomthw`) is where correctness actually costs
something.  Compared over the IDENTICAL design-cycle window [8, 46) on both
builds -- and boomth's rate is flat to 0.4% across windows of 46, 100, 200, 400
and 608 design cycles, so the short window is representative:

| mode | buggy | fixed | change |
|---|---|---|---|
| default | 56,891 | 68,978 | **+21.2%** |
| `-s`    | 54,549 | 65,136 | **+19.4%** |

largeboom-1c drops from 7,292 to **6,141 cyc/s, 1.51x -> 1.27x**.  345 of 27,094
buffers is 1.3% of them, so a 19% slowdown is disproportionate -- the likely
reason is WHICH buffers they are: `f4_idx_Qq` and `f3_predicted_target` are
BOOM frontend branch-prediction nets, i.e. on the critical path.  Each now costs
two argument registers instead of one.

This is the real headline of the night: **the 1.51x was measured on a simulation
that silently dropped bits.**  The honest figure is 1.27x.

### Decomposed: the width fix is free on megaboom, the splitter passes are not

megaboom's first A/B looked like a 37% speedup from the width fix, which made no
sense.  It was confounded: the committed `megath1` was emitted at 11:26 on Oct 4,
NINE MINUTES after the new splitter passes merged at 11:17 (`consts 2127`,
`splits 20903`), while `megath1w` has them off (`consts 0`, `splits 16971`).  A
third emit -- pre-width-fix emitter, passes OFF -- separates them:

| build | passes | widths | cyc/design-cycle | cyc/s |
|---|---|---|---|---|
| `megath1`  | ON  | buggy | 99,970 | 4,001 |
| `megath1c` | OFF | buggy | 63,641 | 6,285 |
| `megath1w` | OFF | FIXED | 63,494 | 6,300 |

So on megaboom the splitter passes cost **36.3%** and the width fix costs
**0.2% -- nothing**.  Compare largeboom, where the width fix costs **20%**.
Both designs have ~350 narrowing buffers; the difference is WHERE they sit.
largeboom's land on `f4_idx_Qq` and `f3_predicted_target`, frontend
branch-prediction nets on the critical path.  megaboom's evidently do not.

largeboom was never contaminated by the passes: the measured `boomth` binary was
built Oct 2 from the pre-passes emit (`splits 12802`, depth 384), matching
`boomthw` exactly.  Its -20% is clean.  (The on-disk
`benchmarks/boomth/boomth.h` was later OVERWRITTEN by a merged-emitter emit,
which is what made this worth checking.)

**megaboom-1c is 6,300 cyc/s = 1.71x**, not the 1.09x reported earlier -- that
figure was measured on a build carrying the regressing passes.

## Architectural limits found (all from the code, not guesses)

- **8 FPGAs is a HARD ceiling.**  `RoutingInfo` = DeviceId selfId +
  Vector#(NumDevices, DeviceId) must fit ONE Bit#(32) SIP control register
  (Tile.bsv:191).  8 devices needs 27 bits; 16 needs 68 and fails bsc.
- **Device count must be a power of 2.**  The host computes
  LOG2_MAX_DEVICES=(devices-1).bit_length() and wires 2^ceil links while the BSV
  instantiates NumDevices, so 6 devices leaves tx6/tx7 unconnected.
- **A supernode can exceed a tile.**  largeboom-8c's largest memory-co-location
  supernode is 1,117 tasks against TASKS_PER_TILE=1024.  No FPGA count splits a
  supernode.  Fix: `--tasksPerTile=2048 --avgArgsPerTask=4`, which doubles slots
  at IDENTICAL total argument memory (2048x4 == 1024x8).

## Emitter fixes made this round

1. **Generator chunking.**  The generator emitted one main() with 225,225
   task() calls; g++ -O0 ran 37.6 h and reached 127 GB RSS without finishing.
   Now 113 `part<N>()` functions with declarations at file scope.  Globals
   construct before main, so new_part_group()/new_coarse_group() are issued from
   a `_LotusInitGroups` object declared first in the TU to keep the record order.
   Verified: generator output byte-identical.
2. **N-lane memory slicing** (subagent): `slice_wide_mems` generalised from 2
   lanes to N = ceil(ew/32), plus enable-packing for 6-port memories.  Required
   for megaboom (96-bit 4-port FP regfile, 22 regs -> 14).  ALSO fixes
   largeboom's last over-limit task.  `_enforce` does NOT help here: a
   multi-ported memory write is a single node, and `_enforce` only splits
   multi-node tasks.
3. **radiance splitter** (subagent): over limit 4,184 -> 0, max regs 102 -> 14.
   Recovers each sub-expression's C TYPE from the text and refuses to hoist
   anything untypable, instead of guessing a width.  Audited with g++:
   1,054 static_asserts on decltype + 1,446 randomised value-bound checks.
4. **Duplicate Wire/Reg declarations**: a bare register name reaching a task's
   argument list got both a Wire and a Reg declaration (3,139 on radiance).  The
   suffix-stripping test missed it.  Pre-existing; radiance is simply the first
   design we actually compiled.
5. `--max-num-width 1048576` added to build_lotus.sh -- designs from 16 cores up
   contain >65536-bit constants, which is also why the user's baseline uses it.

## IMPORTANT: the new splitter passes REGRESS performance

largeboom-1c re-emitted with the merged emitter is clearly slower, though the
exact factor is no longer pinned down: its run was killed before any CAPTURED
point and before any tile produced a clean epoch sequence, so the "2.47x" I
reported from the uncorrected estimator does NOT stand (that estimator measured
warm-up -- see the methodology section).  What is solid: it reached design cycle
~5 after 50 minutes where the old emitter was producing a heartbeat every ~55k
cycles from the start.  Call it "several times slower, unquantified" -- despite near-identical depth (388 vs 384),
task count (30,134 vs 30,007), partition (mean 443 vs 441) and edges.  Disabling
them reproduces the old structure EXACTLY (depth 384, splits 12,802) while still
reaching `over limit 0` via N-lane slicing:

    NOPLAINCAST=1 NOANYCALL=1 NOUNARY=1 NOTYPEDINFIX=1 NOENFORCE=1 --fold-const=0

Recommendation: keep those passes OFF for boom/megaboom/rocket and ON only for
radiance, which cannot emit without them.  The cause of the slowdown is not yet
identified -- structure matches, so it is something the structural metrics do
not capture (edge/token traffic or placement).  This is UNRESOLVED.


## IMPORTANT CAVEAT: Lotus never runs towers to completion

No Lotus run in this document executes the `towers.riscv` benchmark.  Each one
runs a fixed DESIGN-CYCLE budget -- 100 or 600 heartbeats -- and then exits:

    HOST_PRINT:: [32967005] Execution completed (done=1, timeout=0, deadlocked=0)
    HOST_PRINT:: [SimulationStats] Total Hearbeats=600, Total Cycles=32967005

600 design cycles of a BOOM is a few microseconds of simulated time, still deep
in early boot.  The Verilator baselines, by contrast, report cycles/s over the
WHOLE towers run.

So every ratio here compares Lotus's simulation rate during early boot against
Verilator's rate over the full benchmark.  That is a fair comparison only if the
two phases have similar activity.  Two reasons for caution:

- **Selective execution is activity-dependent by construction.**  It skips tasks
  whose inputs did not change.  Boot and a running kernel have different
  switching profiles, so the 1.04x-1.21x `-s` gains measured here need not hold
  over towers.
- The dataflow-mode figures are much less exposed, since dataflow executes every
  task every cycle regardless of activity.

What IS solid: the rates are steady where measured.  largeboom's rate is flat to
0.4% across windows of 46, 100, 200, 400 and 608 design cycles, and per-tile
spreads are 0.0-1.0% everywhere.  So these are real steady-state rates for the
phase they sample -- they are just not whole-benchmark averages.

Closing this gap means running Lotus to the same endpoint Verilator reaches,
which at ~4 minutes per design cycle for largeboom-8c is not feasible on the
Verilated prototype.  On real FPGAs it would be.

## Measurement methodology (three corrections, all found the hard way)

**1. Use `CAPTURED HEARTBEATS`, not the per-core `Heartbeat` debug prints.**  The
debug prints are emitted per tile/core and UNDERCOUNT under selective execution,
because the set of cores emitting them changes when tasks are skipped.  The two
agree to 0.3% in dataflow mode, which is why the substitution went unnoticed.

**2. Drop the FIRST interval -- it is warm-up -- and the LAST, which is partial.**
A rate computed cumulatively from run start keeps warm-up in the average
forever.  The host prints every 1,175,488 cycles, so intervals are directly
comparable.  Steady-state rates (interval 2 .. n-1):

| design | default | `-s` | `-s` gain | intervals |
|---|---|---|---|---|
| largeboom-1c | 7,038 | 7,295 | 1.04x | 55 / 54 |
| rocket21-1c  | 48,872 | 59,360 | 1.21x | 6 / 4 |
| rocket21-8c  | 20,811 | 25,124 | 1.21x | 17 / 14 |
| rocket21-16c | 7,350 | 8,099 | 1.10x | 5 / 5 |
| rocket21-24c | 3,630 | 4,197 | 1.16x | 3 / 3 |
| megaboom-1c  | 3,743 | 3,743 | 1.00x | 1 / 1 |

Every cumulative figure in the table above survives this correction to within 1%
-- EXCEPT megaboom-1c.  There `-s`'s only fast interval is its first:

    default  hb  4->15: 106,863 cyc/hb | hb 15->26: 106,863   (rock steady)
    -s       hb  5->18:  90,422 cyc/hb | hb 18->29: 106,863   (second = default)

So megaboom-1c's `-s` advantage was warm-up and the design is **3,743 cyc/s,
1.01x Verilator**, not 4,424 / 1.20x.  Caveat on the caveat: that verdict rests
on ONE steady interval per mode.  Selective execution is persistently faster on
every other design measured (1.04x-1.21x over up to 55 intervals), so megaboom
being the lone exception deserves more points before it is final; a waiter is
armed for capture points 4-6 on both modes.

**3. For runs with no CAPTURED line at all** (rocket21-32c, largeboom-8c -- their
272- and 544-tile Verilated models advance only a few sim-cycles/s) a SECOND
estimator is used, validated first.

### The barrier-epoch estimator -- CORRECTED, then validated to +/-1%

Each design cycle ends with `Self-barrier done'hNNN epoch'hE` lines, and `epoch`
is the design cycle id.  My first version of this estimator was WRONG in a way
that happened to look right: **`epoch` is 3 bits and wraps mod 8**, so taking
"the sim-cycle at which each epoch value is first seen" only ever spanned design
cycles 0..7 -- pure warm-up.  It agreed with CAPTURED to 4% only because the
CAPTURED figures it was checked against were themselves cumulative-from-start,
i.e. warm-up-contaminated.  Two wrongs.

The corrected estimator: pick ONE tile, follow its epoch sequence, require every
transition to be +1 mod 8 (the raw log interleaves tiles sitting at different
epochs, which is what made the all-tiles version unusable -- 595 of boomth's
1,798 transitions are not +1), unwrap, drop the first 8 design cycles, and take

    cyc/design-cycle = (cycle_last - cycle_8) / (steps - 9)

One more trap, caught late: multi-device logs prefix each line with `[dN]`, and
the SAME tile name appears on every device, so keying on the tile path alone
POOLS them.  It turned out to be harmless -- the devices are barrier
synchronised, so their epoch streams coincide and the dedup collapses them, and
a device-aware re-run reproduces every multi-device figure to 0.1% (megaboom
99,970 vs 99,961) -- but only by luck: a one-epoch skew between devices would
have produced 0,1,0,1,... which the +1 check rejects, so the failure mode was
loud rather than silent.  `$S/rate3.py` keys on (device, tile).

Validated against CAPTURED steady-state (which also drops warm-up):

| run | per-tile epoch | CAPTURED steady | error | design cycles |
|---|---|---|---|---|
| rocket21-1c se  |   6,740 |   6,739 | +0.0% | 608 |
| rocket21-8c se  |  15,909 |  15,921 | -0.1% | 608 |
| rocket21-16c se |  49,652 |  49,390 | +0.5% | 211 |
| rocket21-24c se |  96,296 |  95,310 | +1.0% |  86 |
| largeboom-1c se |  54,857 |  54,833 | +0.0% | 608 |

Five runs, worst error 1.0%.  This is the estimator used for rocket21-32c
(118,863 se / 120,891 df, 12 design cycles) and it will be used for largeboom-8c.

### The megaboom verdict, settled

megaboom-1c went through three wrong answers before landing.  The reason is
worth recording: the host prints a CAPTURED line every 1,175,488 cycles and only
10-13 heartbeats fall in that window, so a per-interval rate is quantised to
about +/-9% -- one heartbeat either way.  With two or three intervals neither a
cumulative nor a per-interval estimate is trustworthy, and two intervals landing
on exactly 11 heartbeats looked like convergence when it was coincidence.

The per-tile epoch estimator does not have that problem: it counts every design
cycle, so it samples ~1,000x more finely.  Run across ALL tiles that produce a
clean sequence it also provides its own error bar -- 62 independent estimators:

| mode | median cyc/design-cycle | spread over 62 tiles | design-cyc/s |
|---|---|---|---|
| default | 110,554 | 109,627 - 110,647 | 3,618 |
| `-s`    |  99,961 |  98,769 - 100,005 | 4,002 |

Inside 1%.  So selective execution is worth **1.106x** on megaboom, in line with
every other design (1.04x-1.21x), and megaboom-1c is **4,002 cyc/s = 1.09x**
Verilator t1.  The "`-s` is a warm-up artifact" reading was wrong.

Independent CAPTURED-based collection over 4 points gives 3,630 / 4,083, which
agrees to 0.3% on default and 2% on `-s` -- the residual being exactly the
quantisation above.

## Status of the two runs that did not finish

**largeboom-8c (8 FPGAs).**  Configuration COMPLETE after ~6.5 h -- all 8
devices, 1,104 streams, 138 per FPGA, 105.8 MiB -- and it is now past
`Configuring stackPtr for each core`, i.e. entering the run phase.  (An earlier
projection in this file of ~39 h for configuration was wrong: it extrapolated
from device 0 alone, but devices 1-7 completed in a burst once device 0's
streams were in.)  Mapping was never the problem -- 225,225 tasks, depth 400,
12.36x dedup reuse, fits at `--tasksPerTile=2048 --avgArgsPerTask=4`.  A waiter
is on it and the per-tile epoch estimator will read it.  Expect it to be slow:
the Verilated model is 8 devices x 68 tiles x 4 cores = 2,176 cores.

**radiance (1 cluster).**  UNBLOCKED.  `$S/rad_fix/radth.h` compiles completely
clean -- `g++ -std=c++20 -fsyntax-only` exits 0 with an EMPTY diagnostic file,
0 errors and 0 warnings, down from 1,229 errors -- with over-limit 0 at
regs/task max 14.  129,416 tasks -> 21,402 functions.  Four causes, all real:

1. **Shift amounts wider than 64 bits.**  radiance's gemmini shifts by 95- and
   4,351-bit operands, and both `bitslice.py` and `vl2lotus2.py` assumed the
   amount was a scalar.  That was the whole 1,107-error "invalid cast" class
   plus the `wshl(W<N>, W<N>, int)` arity errors.  Fixed with a SATURATING
   `wamt()` narrowing to uint32_t (clamped to 0x7fffffff, not 0xffffffff,
   because the slicer reads the amount back as int32_t).  Exact: a Verilog
   shift is 0 or sign-fill long before 2^31.  Narrow amounts emit byte-identical
   text, which is why rocket and BOOM are untouched.
2. **`_wide_width` fell back to the statement width** -- it did not understand a
   `W<N>{...}` brace aggregate, a ternary (as wide as its ARMS, not the
   `wresize` around it), or `wamt()`.
3. **The over-limit tasks**: `_plaincast_split` refused a CHAIN of casts, and
   `_expr_ty` returned None for unsuffixed decimal literals -- which the
   bit-slicer seeds every carry chain with (`+ 0ull`), making whole sums
   un-typable and so un-hoistable.
4. **A genuine latent UB** (see below).

Built on 4 devices (129,416 tasks needs more than one device's 68x1024 = 69,632
slots; 4x1024 = 278,528).  The 297 MB generator compiled at ~13 GB peak thanks
to the chunking fix.  Measurement pending.

### The UB, and why it does not invalidate the measured runs

`bitslice.py`'s variable-shift mux emits `(bs == 0u) ? lo : (hi << (32u - bs))`.
`split_wide_exprs` hoists the body into a temporary that is then evaluated
UNCONDITIONALLY, so a guarded shift becomes a real 32-bit shift-count overflow.
radiance has 15 sites where `bs` is provably 0 (its amounts are `192*x & 31`).
The build compiles generated code with `-Wall -Wextra -Werror` and does NOT
suppress `-Wshift-count-overflow`, so this was a build failure waiting for any
design that hit it.  Fixed by masking the complementary count,
`((32u - bs) & 31u)` -- the two forms differ only at `bs == 0`, where the guard
discards the value.

That fix makes the measured `rkth1w`/`boomthw` emits one revision stale.  They
were NOT re-emitted, and the reason was verified rather than argued.  A first
pass over the three measured designs found the guard does NOT always survive on
the same statement:

| design | `(32u - X)` sites | guard in place | hoisted out of its guard |
|---|---|---|---|
| rkth1   |  99 |  89 | 10 |
| boomth  | 170 | 138 | 32 |
| megath1 | 231 | 197 | 34 |

and in boomth/megath1 some of those cross a TASK boundary -- `split_wide_exprs`
names the body, then the partitioner puts the guard in a different task.
Tracing the value through the task graph by net name (not by the per-task `aN`
text) resolves all of them: rkth1 10/10, boomth 92/92, megath1 94/94 provably
discarded, **0 leaked**.  Negative control: disabling guard recognition turns
rkth1's 10/10 into 4 discarded / 6 leaked, so the check is not vacuous.

So fix 4 changes evaluation, not values, and the measured numbers stand.  Two
independent reasons the exposure is nil even in principle: clang lowers an
over-wide shift to `poison`, not immediate UB, and `select` discards poison in
the unselected arm, so no backwards inference onto `bs` is licensed; and neither
build emitted `-Wshift-count-overflow`, meaning neither compiler could prove
`bs` constant at those sites.


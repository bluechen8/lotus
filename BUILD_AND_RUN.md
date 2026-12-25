# Build and run guide

From a bare machine to a Lotus measurement, including bringing up new RTL.

- [1. Setup](#1-setup)
- [2. Build and run a paper design](#2-build-and-run-a-paper-design)
- [3. Reading the results](#3-reading-the-results)
- [4. End-to-end: new RTL on Lotus](#4-end-to-end-new-rtl-on-lotus)
- [5. Configuration reference](#5-configuration-reference)
- [6. Troubleshooting](#6-troubleshooting)

---

## 1. Setup

```sh
./setup.sh                 # system packages + bsc + ext/
./setup.sh --rtl2lotus     # also yosys + RV64 toolchain, for section 4
./setup.sh --check         # verify an existing install, change nothing
```

Budget **~35 GB of disk and 1-2 h** on a first run; LLVM and the RISC-V
toolchain dominate.

### What comes from where

`scons` clones and builds everything under `ext/` on first run. The version
pins live in `SConstruct` (search `buildExtSw`), not in `setup.sh`:

| dependency | pin | built by |
|---|---|---|
| Verilator | **v4.228** | scons |
| Lotus LLVM | `llvmorg-21.1.4` + `misc/lotus_llvm_patch/riscv_lotus_task_cc.patch` | scons |
| RISC-V toolchain | `riscv-gnu-toolchain` 2026.06.06, `rv32ima/ilp32` | scons |
| Minispec, Spike, riscv-pk, PaToH | upstream head / vendor tarball | scons |
| **Bluespec `bsc`** | **2024.01** | **you** -- `setup.sh` fetches it |
| yosys, RV64 toolchain | distro | only for section 4 |

The Verilator pin is load-bearing: `--vlOptFast` exists because 4.228 defaults
`OPT_FAST` to `-Os` (optimise for *size*), and `axiDefs()` in `SConstruct`
works around its preprocessor token limit at high memory-channel counts.

`ext/` is deliberately not in this repo (35 GB of third-party code).

---

## 2. Build and run a paper design

The eight designs behind `Lotus_Paper_Result/main_res` ship as compressed
emits, so you do **not** need the ~34 GB of DUT RTL:

```sh
cd benchmarks && for f in emit-archives/*.tar.xz; do tar -xf "$f"; done && cd ..
```

| archive | design | archive | design |
|---|---|---|---|
| `rkt256` | rocket-1c | `rkt32_256` | rocket-32c |
| `rkt8_256` | rocket-8c | `lb1_256` | largeboom-1c |
| `rkt16_256` | rocket-16c | `mb1_256` | megaboom-1c |
| `rkt24_256` | rocket-24c | `gm64_ms` | gemmini-64 |

Build, in the paper configuration (64 tiles x 4 cores, TPT=4096, 128 KB L2):

```sh
export PATH=$HOME/tools/bsc-2024.01-ubuntu-24.04/bin:$PATH
PYTHONHASHSEED=0 PATOH_SEED=1 scons build/fast64t4096e/rkt256__1u_nc.vl \
    --cfg=fast --tiles=64 --tasksPerTile=4096 \
    --vlThreads=16 --vlJobs=16 -j$(nproc)
```

> **Always set `PYTHONHASHSEED=0 PATOH_SEED=1`.** PaToH seeds its randomiser
> from the clock unless told otherwise, and `PYTHONHASHSEED` fixes dict/set
> iteration order feeding the partitioner. With both set, placement is
> bit-reproducible; without them it is not.

Run:

```sh
VL=build/fast64t4096e/rkt256__1u_nc.vl
LOTUS_SIM_HEARTBEATS=100000 $VL           # dataflow  (every task fires each design cycle)
LOTUS_SIM_HEARTBEATS=150    $VL -s        # selective (only tasks whose inputs changed)
```

`LOTUS_SIM_HEARTBEATS` counts **design cycles of the DUT**, not Lotus cycles.

Designs with DUT memory need their hex images at the absolute path compiled
into the binary (`MEMRT=1`); see
`Lotus_Paper_Result/main_res/repro/dutmem/RESTORE.md`. `ntt2048` needs none.

### Stopping a run and getting counters

Runs are normally time-boxed. The perf dump happens on **SIGTERM**, not
SIGKILL, and takes up to tens of minutes on large configs:

```sh
LOTUS_SIM_HEARTBEATS=100000 $VL > DF.run.log 2>&1 &
VP=$!; sleep 1800
kill -TERM $VP                             # NOT -9
while [ ! -s "$VL.DF.perf_counters.parent" ]; do sleep 10; done
```

Killing with `-9` before the file appears loses every counter for that run.

---

## 3. Reading the results

Two numbers matter.

**Cycle rate** -- least-squares fit over the `CAPTURED HEARTBEATS=h Cycles=c`
lines, dropping the final saturated point, so startup cancels:

```
cyc/design-cycle = slope of c vs h
```

**Core utilisation and task rate** -- from the perf JSON only:

```sh
cd Lotus_Paper_Result/main_res
./scripts/refinalize.sh tile_64        # cycle rates, task rates, core utilisation
```

Note the task rate is a **Lotus task** rate. The selective/dataflow ratio is
how many *tasks* are skipped; it is **not** the switching activity of the
simulated circuit, and the two must not be conflated.

---

## 4. End-to-end: new RTL on Lotus

Stock Lotus takes a hand-written C++ task program. `rtl2lotus/` is a Verilog
front end: Verilog in, the same C++ task program out. From `gen<bench>.cpp`
onward the stock flow is unchanged.

```
Verilog RTL
  |- yosys: proc; async2sync      only async-reset modules, spliced back
  |- verilator --xml-only         stock verilator as a front end
  |- flatten.py                   hierarchy -> one flat netlist (a DAG)
  |- bitslice.py                  >64-bit values -> 32-bit words
  '- vl2lotus_part.py             pack into tasks, buffer fan-out, emit
       -> <b>.h, gen<b>.cpp, <b>_sim.h
```

A full worked example (largeboom-1c running `towers`, every command) is in
**`rtl2lotus/README.md`**. The shape:

```sh
D=$PWD/rtl2lotus; W=$HOME/work; mkdir -p $W

# 1. yosys + splice + verilator XML
$D/flow/build_lotus.sh $RTL TestHarness $W $D/validate/stubs.v

# 2. boot without a DTM
$D/harness/patch_reset_vector.sh $W/.work/TestHarness_a2s.v $W/TestHarness_boot.v

# 3. wrap the SoC in a compact AXI memory, re-emit XML
python3 $D/harness/mk_wrapper.py $W/xml0/V<Top>.xml $W/top.v top
verilator --xml-only --top-module top -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml $W/TestHarness_boot.v $D/validate/stubs.v \
          $D/harness/axi_mem.v $W/top.v

# 4. workload image -> 8 byte-lane hex files
riscv64-unknown-elf-objcopy -O binary <workload>.riscv $W/w.bin
python3 $D/harness/mklanes.py $W/w.bin $W/lanes 15

# 5. emit the task program
MI=$(for i in 0 1 2 3 4 5 6 7; do printf "dram__mem%d=$W/lanes/lane%d.hex," $i $i; done | sed 's/,$//')
XCYCLE=1 FOLIMIT=24 FOGROUP=8 PARTIAL_WIDE=1 MEMRT=1 \
python3 $D/flow/vl2lotus_part.py $W/xml/Vtop.xml top benchmarks/<name>/<name> \
        --cost=regs --max-args=14 --reset=8 --mem-init="$MI"
cp $D/flow/wide.h benchmarks/<name>/

# 6. equivalence check vs Verilator -- REQUIRED after any emitter change
python3 $D/validate/mk_tb.py $W/xml/Vtop.xml top benchmarks/<name>/<name> $W/tb.cpp
#    3 seeds x 20,000 cycles; expect "0 mismatches -> PASS"

# 7. build and run (section 2)
```

### The knobs that matter

| env / flag | what it does |
|---|---|
| `MEMRT=1` | emit a **runtime hex load** instead of baked-in memory literals. Required for large DUT memories -- without it the generated C++ is unmanageable. Compiles an **absolute** path into the binary. |
| `XCYCLE=1` | buffer cross-cycle register fan-out. Needed when a register is read by more tasks than the 63-recipe hardware cap. |
| `LEVELPACK=0` | use the greedy packer that produced the paper's emits. The default packer is level-aware: it never packs logic that would delay a task, and joins independent logic only within one RTL instance. |
| `FOLIMIT`, `FOGROUP` | fan-out buffer tree width / grouping |
| `UNITSTATS=1` | print what the packer starts from: sizes of the fanout-free cones, how many had to be split for the budget, and readers per value. The output does not change; `UNITSTATS_EXIT=1` stops after printing |
| `--max-args=14` | effective cap for splitting expressions, and for whole tasks with `LEVELPACK=0`; the hardware field is 15 (RV32 arg registers), which is what the default packer fills tasks to |
| `--cost=regs` | packing cost metric |
| `--fold-const=0` | do not bake constants into the code. The default bakes them in (with `LEVELPACK=0` it does not, like the paper's emits), so a constant takes no argument register and is never sent between tasks |

### Two hard limits to design against

- **15 arguments per task** (effective 14). `split_wide_exprs` breaks
  expressions that would exceed it.
- **63 out-edges per task** -- a 6-bit hardware field. `add_fanout_buffers`
  inserts buffer trees, and the packer never forms a task whose outputs
  together would exceed the limit (`recipes/task` in the emit summary). A net read
  by hundreds of distinct tasks that escapes
  buffering will fail to map; this is what blocked the `radiance` design, where
  one `Reg<uint8_t>` was read by 720 task calls and produced 776 recipes.

### Will it fit?

After emitting, check the partition before a long build:

```sh
python3 -c "
import collections,sys
v=[int(x) for x in open(sys.argv[1]) if x.strip()]
c=collections.Counter(v); s=sorted(c.values())
print(f'tasks={len(v):,} tiles={len(c)} busiest={s[-1]:,}')" \
  build/<cfg>/<bench>__1u_nc/part_graph.hgr.*.part.<N>
```

`busiest` must be under `--tasksPerTile`. If it is not, raise `--tasksPerTile`
(costs SRAM on an ASIC, roughly 2x per doubling) or raise `--tiles`.

---

## 5. Configuration reference

| flag | meaning |
|---|---|
| `--cfg=fast` | the paper/FPGA config: 128 KB L2 / 2 banks, 4 tiles per switch port and per memory channel, 380 MHz |
| `--cfg=serial` | simulation-oriented: 512 KB L2 / 4 banks, 1/1 |
| `--tiles=N` | tile count. **>=256 needs the hierarchical SIP mux** in this fork |
| `--coresPerTile=N` | default 4 |
| `--tasksPerTile=N` | task slots per tile (TPT) |
| `--l2CacheSizeKb` | **total**, not per bank (`BankSize = Total / Banks`) |
| `--vlThreads=N` | Verilator **runtime** model threads. 16 is a good default; the model barriers every cycle, so oversubscribing collapses performance non-linearly |
| `--vlJobs=N` | Verilator codegen/build parallelism (its `-j`) |
| `--nttSize=N` | NTT point count; 2048 matches the paper |

The build directory name encodes the config, e.g. `build/fast64t4096e` =
fast / 64 tiles / 4096 tasks per tile.

**Do not oversubscribe `--vlThreads` across concurrent runs.** Eight
simulations at 16 threads on 96 cores measured **146 cyc/s versus 8,700 solo**
-- a 60x collapse. Keep total runtime threads at or below core count.

---

## 6. Troubleshooting

| symptom | cause |
|---|---|
| hangs after `Configuring stackPtr for each core`, 100% CPU, no output | tile-index overflow at `N_TILES>=256`. Fixed in this fork (`uint8_t` -> `uint32_t` in `host.cpp`); if you see it, you are on an unpatched tree. |
| run ends, **no `*.perf_counters.parent`** | killed with `-9`, or the dump window was too short. Use `SIGTERM` and wait for the file. |
| `[meminit] cannot open .../lane0.hex` | DUT memory images absent. The path is compiled in absolutely; see `repro/dutmem/RESTORE.md`. |
| `AssertionError: struct_alloc.size` during emit | `--tasksPerTile` too small for the design. |
| placement differs between builds | `PATOH_SEED` / `PYTHONHASHSEED` not set. |
| model far slower than expected | `--vlOptFast` not applied (verilator 4.228 defaults to `-Os`), or runtime threads oversubscribed. |
| `Too many preprocessor tokens on a line` | high memory-channel count; `axiDefs()` in `SConstruct` handles this -- check you have the patch. |

### Determinism

Builds and runs are reproducible. Verified 2026-11-05: rocket-1c rebuilt from
scratch reproduced the archived placement **byte-identically** (4,297
vertices, 64 tiles, busiest 119) and measured **8,766.8 vs 8,766.0
cyc/design-cycle**, with an identical first capture `(58, 522563)`.

The Verilator memory model is fixed-seeded (`std::mt19937 randInt(42)` in
`host/hw_verilator.cpp`), overridable by env var.

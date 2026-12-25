# rtl2lotus — a Verilog front end for Lotus

Lotus's input is a hand-written C++ task program (`benchmarks/ntt/ntt.h` +
`genNtt.cpp`); it has no RTL front end. This directory is one: Verilog in,
the same C++ task program out. From `gen<bench>.cpp` onward the stock Lotus
flow is used unchanged.

Everything here is reproducible from the repo plus the RTL in
`/home/ubuntu/SpMV_Sim/rtl/`. Nothing depends on a scratch directory.

---

## Flow

```
Verilog RTL
  ├─ yosys: proc; async2sync        only on async-reset modules, spliced back
  ├─ verilator --xml-only           STOCK verilator (v4.228), used as a front end
  ├─ flatten.py                     hierarchy -> one flat netlist (makes it a DAG)
  ├─ bitslice.py                    >64-bit values -> 32-bit words
  └─ vl2lotus_part.py
       ├─ copy_propagate / prune_dead
       ├─ constfold.py              bake constants into the expressions that read them
       ├─ ternary_regs              guarded flop chains -> nested ternary
       ├─ split_wide_exprs          break expressions over the 15-register cap
       ├─ add_reset                 drive reset (Lotus has no testbench notion)
       ├─ partition()               THE PACKER: netlist -> tasks
       ├─ add_fanout_buffers        satisfy RECIPES_PER_TASK = 63
       └─ emit -> <b>.h, gen<b>.cpp, <b>_sim.h
```

`<b>_sim.h` is a reference executor used only for validation.

## Layout

| path | what |
|---|---|
| `flow/build_lotus.sh` | yosys -> splice -> verilator --xml-only |
| `flow/a2s_splice.py` | splice async2sync modules back into the original RTL |
| `flow/flatten.py` | hierarchy flattening, TLMonitor pruning |
| `flow/bitslice.py` | wide-value slicing (carry chains, shift muxes) |
| `flow/vl2lotus_part.py` | packer, fan-out buffers, emitter |
| `flow/constfold.py` | constant propagation over the emitted C++ expressions |
| `flow/vl2lotus2.py` | module-granularity emitter (validation reference) |
| `flow/wide.h` | `W<N>` runtime helpers, RV32-safe; LEVELPACK emits define `WIDE_INLINE` to force them inline |
| `validate/mk_tb.py` | builds a Verilator-vs-generated equivalence testbench |
| `validate/validate_part.sh` | runs it for a partitioned design |
| `validate/stubs.v` | EICG_wrapper / SimDTM / plusarg_reader stubs |
| `harness/axi_mem.v` | compact AXI4 slave (Chipyard's AXI4RAM is 256 MiB) |
| `harness/mk_wrapper.py` | generates `<soc>_mem_top.v` from the XML |
| `harness/patch_reset_vector.sh` | 0x10040 (_hang) -> 0x10000 (_start) |
| `harness/mklanes.py` | memory image -> 8 byte-lane hex files |
| `harness/prog.c`, `start.S`, `link.ld` | small bare-metal RV64 workload |
| `experiments/mtk_*.py` | mt-KaHyPar granularity study (negative result) |
| `results/*.md` | measured numbers |

## Reproducing largeboom-1c running towers

```bash
R=/home/ubuntu/SpMV_Sim/rtl/largeboom-1c/TestHarness.v
D=/home/ubuntu/lotus/rtl2lotus; W=$HOME/boomwork; mkdir -p $W

# 1. yosys + splice + verilator XML
$D/flow/build_lotus.sh $R TestHarness $W $D/validate/stubs.v

# 2. reset vector, so the hart boots without a DTM
$D/harness/patch_reset_vector.sh $W/.work/TestHarness_a2s.v $W/TestHarness_boot.v

# 3. SoC + 256 KiB AXI memory wrapper
verilator --xml-only --top-module ExampleRocketSystem -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml0 $W/TestHarness_boot.v $D/validate/stubs.v
python3 $D/harness/mk_wrapper.py $W/xml0/VExampleRocketSystem.xml $W/boom_mem_top.v boom_mem_top
verilator --xml-only --top-module boom_mem_top -Wno-fatal --unroll-count 20000 \
          --Mdir $W/xml $W/TestHarness_boot.v $D/validate/stubs.v $D/harness/axi_mem.v $W/boom_mem_top.v

# 4. workload image (unmodified towers.riscv)
riscv64-unknown-elf-objcopy -O binary /home/ubuntu/SpMV_Sim/benchmarks/towers.riscv $W/towers.bin
python3 $D/harness/mklanes.py $W/towers.bin $W/lanes 15

# 5. emit the Lotus task program
MI=$(for i in 0 1 2 3 4 5 6 7; do printf "dram__mem%d=$W/lanes/lane%d.hex," $i $i; done | sed 's/,$//')
LEVELPACK=0 XCYCLE=1 FOLIMIT=24 FOGROUP=8 PARTIAL_WIDE=1 \
python3 $D/flow/vl2lotus_part.py $W/xml/Vboom_mem_top.xml boom_mem_top \
        /home/ubuntu/lotus/benchmarks/boom/boom \
        --cost=regs --max-args=14 --reset=8 --mem-init="$MI"
cp $D/flow/wide.h /home/ubuntu/lotus/benchmarks/boom/

# 6. equivalence check against Verilator (REQUIRED after any emitter change)
#    3 seeds x 20,000 cycles, expect "0 mismatches -> PASS"
python3 $D/validate/mk_tb.py $W/xml/Vboom_mem_top.xml boom_mem_top \
        /home/ubuntu/lotus/benchmarks/boom/boom $W/tb.cpp

# 7. build and run
cd /home/ubuntu/lotus
PYTHONHASHSEED=0 PATOH_SEED=1 scons build/serial68t4c/boom__1u_nc.vl \
      --cfg=serial --tiles=68 --coresPerTile=4 -j32
LOTUS_SIM_HEARTBEATS=600 build/serial68t4c/boom__1u_nc.vl        # dataflow
LOTUS_SIM_HEARTBEATS=600 build/serial68t4c/boom__1u_nc.vl -s     # selective
```

`objcopy` must resolve to the RV32 toolchain's for step 7's hex stage; put a
shim ahead of it on PATH (`objcopy -> riscv32-unknown-elf-objcopy`).

## Measured results

All at the paper's assumed 400 MHz, on the stock tile
(`avgArgsPerTask=4`, `tasksPerTile=2048`, `maxArgsPerTask=15`, 68 tiles x 4 cores).
Rate = (c2-c1)/(h2-h1) over heartbeat captures, so startup drops out.

| design | workload | mode | cyc/design-cycle | rate | vs verilator 1t |
|---|---|---|---|---|---|
| ntt512 (hand-written) | built-in | dataflow, coarsened | 266 | 1,501 kHz | **33.0x** |
| ntt512 (hand-written) | built-in | dataflow, plain | 298 | 1,345 kHz | 29.6x |
| rocket21-1c | towers | dataflow | 6,411 | 62.4 kHz | 0.69x |
| rocket21-1c | towers | selective | 4,927 | 81.2 kHz | — |
| largeboom-1c | towers | dataflow, 1 FPGA | 66,469 | 6.02 kHz | 0.48x |
| largeboom-1c | towers | dataflow, 1 FPGA, improved packer | 56,325 | 7.10 kHz | 0.57x |
| largeboom-1c | towers | dataflow, 1 FPGA, packed buffers | 54,390 | 7.35 kHz | 0.58x |
| largeboom-1c | towers | selective, 1 FPGA, packed buffers | 53,319 | 7.50 kHz | — |
| largeboom-1c | towers | selective, 1 FPGA | 64,287 | 6.22 kHz | — |
| largeboom-1c | towers | dataflow, 2 FPGAs, old packer | 54,157 | 7.39 kHz | 0.59x |
| largeboom-1c | towers | **dataflow, 2 FPGAs, packed buffers** | **53,095** | **7.53 kHz** | 0.60x |
| largeboom-1c | towers | selective, 2 FPGAs, packed buffers | 53,095 | 7.53 kHz | — |

### On the REAL prototype config (`--cfg=fast`, Table I hardware)

Everything above ran on `serial68t4c`, which has 2x the task slots, 2x the
argument memory and 4x the L2 of the shipped prototype and likely does not fit a
U55C.  These are the numbers on hardware that corresponds to the paper's FPGA:

| design | config | FPGAs | mode | cyc/design-cycle | rate | vs Verilator 1t |
|---|---|---|---|---|---|---|
| largeboom-1c | fast | 2 | dataflow | 55,543 | 7.20 kHz | 0.57x |
| largeboom-1c | fast | 2 | selective | 55,051 | 7.27 kHz | 0.58x |
| largeboom-1c | fast + L2 64KB/args 8192 | **1** | selective | 53,967 | 7.41 kHz | 0.59x |
| rocket21-8c | fast + L2 64KB/args 8192 | 1 | dataflow | 20,582 | 19.4 kHz | 1.76x |
| rocket21-8c | fast + L2 64KB/args 8192 | 1 | **selective** | 17,177 | **23.3 kHz** | **2.12x** |

Verilator 1-thread baselines: largeboom-1c 12.6 kHz, rocket21-1c 90.4 kHz,
rocket21-8c 11.0 kHz.

**Lotus loses on one core and wins on eight.**  Its cost tracks dependence
DEPTH, Verilator's tracks WORK.  1c -> 8c: Verilator slows 8.2x, Lotus 2.7x, and
the task-graph critical path actually SHRINKS (109 -> 98 hops).  See
`results/results_prototype_and_multicore.md` for the full analysis, including why
largeboom-1c is 91.9% idle and why that is the 15-register ABI rather than our
mapping.

Verilator single-thread on the same designs, same host:
ntt512 45.4 kHz, rocket21-1c 90.4 kHz, largeboom-1c 12.6 kHz.

Notable:
- **2 FPGAs buys 1.23x, not 2x.** These designs are dependence-bound.
- **Selective execution is ~1.0-1.3x** on every design measured, against the
  paper's 2.3x gmean. NTT has no activity factor to exploit at all.
- **Coarsening is worth 1.12x** on NTT, the only design where it runs.
- Hand-written NTT is 266 cyc/design-cycle; mechanically generated rocket is
  6,411. That ~24x is the cost of the missing front end, and is the number to
  beat.

## Known limitations

- **Coarsening and temporal unrolling are unavailable to generated designs.**
  `lotus_exec.py` gates them on a hand-written `<app>_coarsened_families()`;
  only `ntt` and `systolic` have one.
- **Cost tracks task count only weakly across packer changes.** Cutting largeboom
  from 71,506 to 29,730 tasks (2.41x) gave 1.22x -- 16% of linear, and the second
  halving bought only 1.03x. These designs are dependence-bound: 2 FPGAs buy
  1.23x and selective execution ~1.0x. The packer is finished; further
  granularity work has a measured ceiling of a few percent.
  See `results/results_improved_packer.md`.
- **The packer leaves the register budget underused.** Median task = 2 of 15
  registers; ~59% of all tasks are fan-out buffers. An improved packer
  (two accumulators + right-sized buffers) reaches 44,791 tasks at mean 7.0
  and **validates bit-exact**, but does not build: it produces 2 tasks above
  the 15-register cap (BOOM's 4-port integer register file is 18) that Lotus's
  allocator cannot spill. Fixing that needs either 64-bit memory/data slicing
  or splitting the multi-port memory write across tasks.
- `--mem-init` bakes the image into the generated source; there is no runtime
  loader. Lotus's `Reg<T>(filename)` constructor exists but is not implemented
  (`SConscript` zero-fills it).
- The AXI memory aliases addresses modulo its size. 256 KiB suits towers
  (image + a stack 128 KiB above `_end`); a larger binary needs a bigger window.

## Changes made to the Lotus tree

3 files, ~145 lines, every hunk marked `NOTE(claude)`. Nothing under `lotus/`.

`benchmarks/lib/lotus_exec.py`
- **bug**: `getBestPickFromTile` const-input path was missing the
  `numRegs() <= 1` guard its sibling path has -> `assert nr > 1`.
- **bug**: a bare `assert False` where the author's own `break` sat unreachable
  one line below, killing the search on the first unreducible task.
- **bug**: the picker skipped every task with `allocToNumMovRegs == 0`, so a
  task reading only off-tile values was never a candidate even when reducible.
- `PATOH_SEED` support (PaToH seeded from the clock, so mappings were not
  reproducible run to run).
- `init_val` padding for trailing struct alignment; divide-by-zero guard in
  `print_stats`.
- tasks are weighed for placement with the compile command of the final program
  (`--taskCxx`, passed by `benchmarks/SConscript`), not with g++.  This changes
  the placement of every benchmark, the `LEVELPACK=0` baseline included.  A weight
  is still an estimate: tasks are weighed on their own, reading inputs from memory,
  while the program inlines each into a wrapper that has them in registers.
- diagnostics for the allocator and recipe limits (safe to drop).

`SConstruct` — `--avgArgsPerTask` override, reflected in the build dir name so
configurations cannot silently overwrite each other.

`benchmarks/SConscript` — generator compiled `-O0` not `-O3` (a 44 MB generated
source took hours at -O3), `PYTHONHASHSEED=0` for reproducibility, warning
suppressions for generated code, and the `ers` / `boom` benchmark registrations.

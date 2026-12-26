# Lotus mapping constraints: what they are, and where they bite

Everything here is read off the source or measured in this tree; nothing is
inferred from the paper.  Line references are to the files as of this writing.

---

## 0. The flow, and which stage owns which constraint

```
  your RTL (TestHarness.v)
      |
      |  rk_shrink.py            shrink AXI4RAM 256 MiB -> 256 KiB
      |  yosys proc + async2sync + a2s_splice.py
      |  patch_reset_vector.sh
      |  verilator --xml-only
      v
  VTestHarness.xml
      |
      |  vl2lotus_part.py        <<< enforces the PER-TASK constraints
      v
  <p>.h        task bodies        "over limit : 0"  <- the proof they are met
  gen<p>.cpp   graph generator
  <p>_sim.h    reference executor (for the Verilator equivalence gate)
      |
      |  g++ -O0 ; run generator  -> task graph as text
      v
  lotus_exec.py                  <<< enforces PLACEMENT, then PER-TILE
      |    union-find over memories      -> supernodes
      |    (optional) unroll, coarsen
      |    PaToH hypergraph partition    -> tasks to tiles
      |    register_alloc + spilling     -> fit each tile's arg pool
      v
  <bench>.cpp + host_init
      |
      |  clang --target=riscv32 -O3 ; link with host + Verilated Lotus RTL
      v
  <bench>.vl
```

Two properties follow from this split and are worth internalising:

1. **The emitter is device-agnostic.**  The same `<p>.h` builds for 1, 2, 4 or
   8 devices.  Nothing about FPGA count reaches `vl2lotus_part.py`.
2. **The two stages cannot cover for each other.**  `lotus_exec` only ever
   *merges* (coarsening) and *places*; it has no splitting machinery, and hands
   you `assert self.numRegs() < maxArgsPerTask` if the emitter gave it a task
   that is too big.  The emitter, conversely, knows nothing about tiles.

A design can therefore emit perfectly -- `over limit 0`, compiles clean -- and
still be unmappable.  That is exactly radiance and gemmini.

---

## 1. PER-TASK constraints  (stage: `vl2lotus_part.py`)

A task is a C function compiled for one RISC-V core on a tile.  The tile's
**task unit** waits until every input has arrived, writes the inputs directly
into the core's registers, runs the core, then ships the outputs onward.  Each
constraint comes from one of those three steps.

### 1a. <= 15 argument registers

| | |
|---|---|
| source | `"maxArgsPerTask": 15` in SConstruct; LLVM RISC-V calling convention |
| enforced by | `partition(F, max_args, max_stmts, cost)` |
| when | during emit |
| failure | the task cannot receive its inputs |

Arguments are **not** passed on a stack -- the task unit writes them into the
core's registers at dispatch, so there is nowhere to spill.  This is why stock
gcc cannot be used at all; from `benchmarks/SConscript:400`:

> gcc ... will not work with tasks of > 7 args due to calling convention; use LOTUS_LLVM!

**It counts 32-bit words, not arguments** (`regcost`, vl2lotus_part.py:29):

```
1..32 bits   (uint8_t, uint32_t)    -> 1 register
33..64 bits  (unsigned long long)   -> 2 registers
65+ bits     (W<k>) with PARTIAL_WIDE -> 1 (pointer)
a memory array                      -> 1 (pointer)
```

So 10 named arguments can cost 14 registers and 8 can cost 15.  This is also
why the fanout-buffer width bug mattered: 345 buffers in largeboom were
declared `uint32_t` (1 register) against a 64-bit source (2), so the compiler's
accounting said "fits" when the hardware said otherwise.

**Fixed by** splitting an expression into sub-expressions -- `_top_split`,
`_shift_split`, `_call_split`, `_agg_split`, `_cast_split`, `_ternary_split`,
`_peel1`, plus the aggressive `_anycall_split`, `_unary_split`,
`_typed_infix_split`, `_plaincast_split`.

**NOT fixable by splitting** when the task is a single indivisible node.  From
`slice_wide_mems`' own docstring:

> BOOM's 4-port integer register file is one task of 18 registers: memory Qq +
> Dd (2) + 4 ports x (index 1 + enable 1 + 64-bit data 2) = 18, and Lotus's cap
> is 15.  **No expression splitting helps -- it is a multi-port memory write,
> not an expression.**

Three escape hatches exist, each with a cost:

| mechanism | handles | cost |
|---|---|---|
| `slice_wide_mems` | multi-ported wide memories (N 32-bit lanes) | extra recombination reads |
| `PARTIAL_WIDE=1` | values > 64 bits passed by pointer | indirection |
| aggressive splitter passes | gemmini's task reading 65 sliced words of one 2080-bit register | **-20% largeboom, -36% megaboom** |

### 1b. <= 63 out-edges ("recipes")

| | |
|---|---|
| source | `"maxOutEdgesPerTask": 63`; `NumOutEdges = Bit#(TLog#(MaxOutEdgesPerTask+1))` = **6 bits** |
| enforced by | `add_fanout_buffers()` per net; the packer's recipe bound per task |
| when | during emit |
| failure | the task cannot address all its consumers |

63 is not a design preference, it is 2^6 - 1.  The config says so directly:

> set to 2^k-1 to maximize bits usage, e.g., 31 rake 5-bit offsets, but 32 requires 6 bits

RTL violates this constantly -- a reset, a clock enable or a predictor index may
be read by thousands of nets.  One rocket flop had **1,032** consumers.

**Fixed by** a *tree* of copy tasks, each feeding at most `FOGROUP` children.
This is the one constraint with a guaranteed fix: you can always add another
level.  The only cost is depth, `log_group(readers)`.

The limit is per task, not per net: 14 outputs with 8 readers each need 112
out-edges although no net is large.  The default packer never
forms a task whose recipes could exceed 62, whatever joins other tasks later.
Only a single value can still be over on its own (a widely read flop without
`XCYCLE=1`, or a very wide value); the emitter then stops with an error.

Edges coming **in** have the same limit (`MaxInEdges = 63`, `lotus/taskUnit/Include.bsv`),
and `lotus_exec` does not check it: past it the counter wraps and the task fires early.
A task gets one per argument register that another task writes, plus one back from
every task that reads it.  The packer and the final check bound both directions.

It does require `XCYCLE=1`.  A flop is written as `X_Dd` and read as `X_Qq`, so
without that the cross-cycle edge is invisible to the buffer pass and a widely
read flop still blows the limit -- which is what originally blocked BOOM.

### 1c. <= 32 statements

| | |
|---|---|
| source | `--max-stmts`, default 32 (vl2lotus_part.py:2350) |
| enforced by | `partition()` |
| failure | **none** -- the partitioner just starts a new task |

Not a hardware limit.  A tuning knob trading task count against task size;
without it the partitioner would build enormous tasks that serialise work one
core could have shared.

---

## 2. PLACEMENT constraint  (stage: `lotus_exec.py`, before mapping)

**Tasks that communicate through a memory must be on the same tile.**

A memory array lives in one tile's local memory, so every task touching it must
run on that tile's cores.  `lotus_exec` encodes this as a union-find over the
task graph *before* any tile is chosen (lotus_exec.py:4743):

```python
# 2. Based memory communication must be mapped in the same tile
for v in vars_:
    if force_union_pred(v):
        w = idx_of[v.writer]
        for r in v.readers:
            dsu.union(w, idx_of[r])       # writer + every reader -> one blob

# 3. Based on mem communication that's physical (not virtual)
for pv in physical_vars:
    ...                                   # all unroll copies share one physical memory
```

The partitioner receives a graph in which these blobs are already fused.  It
chooses *which* tile a blob goes to; splitting it is not representable.

A post-mapping assertion confirms it held (lotus_exec.py:5158):

```python
assert w.mappedTo == r.mappedTo, "Mem communication has to be same tile"
```

**This is the constraint that more hardware does not fix.**  Verified twice by
building the same design at two device counts and diffing the worst tiles:

```
gemmini-64   worst tile 15,442 regs at 2 devices AND 15,442 at 4 devices
radiance     worst tile 38,128 regs at 4 devices AND 38,128 at 8 devices
```

Identical demand, merely placed elsewhere.

Note step 3: because unroll copies share one `physical_var`, **temporal
unrolling multiplies this blob by U**.  Unrolling a design that is already
supernode-bound makes it strictly worse.

---

## 3. PER-TILE constraints  (stage: `lotus_exec.py`, mapping + allocation)

Both live in the tile's task unit.  One is a *count*, the other a *sum*, and
that distinction decides which designs fit.

### 3a. <= 1024 task slots -- an addressing limit

```bsv
TasksPerTile = `NUM_TASKS_PER_TILE_DEFINE    // 1024 (fast) or 2048 (serial)
TaskIdBits   = TLog#(TasksPerTile)           // 10
TaskId       = Bit#(TaskIdBits)
```

`TaskId` is a 10-bit field -- the same kind of limit as the 6-bit out-edge
counter, one level up.  Every per-task structure in the task unit is indexed by
it, so `tasksPerTile` sets the depth of all of them at once:

```bsv
firstArgIdxMem         XRAM#(TaskId, ArgMemIdx)      "block"   // BRAM
numInEdgesMinusOneMem  XRAM#(TaskId, NumInEdges)     "auto"
inEdgesArrivedMem      XRAM#(SubCycledTaskIdx, ...)  "auto"    // 2x, double-buffered
taskIsSkippableMem     XRAM#(SubCycledTaskIdx, Bool) "auto"    // 2x
```

### 3b. argument pool: sum(args) <= avgArgsPerTask x tasksPerTile

```bsv
ArgPair         = Vector#(2, Word)                       // 64 bits
ArgPairsPerTask = TDiv#(AvgArgsPerTask, 2)               // 8/2 = 4
ArgMemIdxBits   = TLog#(ArgPairsPerTask * 2^TaskIdBits)  // log2(4 x 1024) = 12
argsMemXram     = Vector#(2, XRAM#(ArgMemIdx, ArgPair)) "ultra"   // URAM, 2x
```

One URAM of 2^12 = 4,096 pairs = **8,192 words**, instantiated twice because
`NumSubCycles = 2` (two design cycles in flight).

The critical property: **it is one shared pool, not per-task slots.**
Arguments are packed contiguously and `firstArgIdxMem[taskId]` records where
each task's block starts.  A task using 2 words takes 2; one using 14 takes 14.
The allocation is **static** -- every task mapped to the tile owns its block for
the whole run.

So the condition is, over **in + out** arguments (both occupy the pool, since an
output is where the core writes its result before the task unit ships it):

```
sum( in+out argument registers of every task mapped to this tile )  <=  8,192
```

which is literally the diagnostic:

```
OVERFLOW tile=(1,63)  tileRegs=15442  numArgsPerTile=8192
          ^ the sum                     ^ the pool
```

### Which of the two binds first

They break even when mean args/task equals `avgArgsPerTask`.  Measured means are
all **above** 8, so the pool runs dry before the slots do:

| design | mean args/task | tile fills at (8192/mean) | slots |
|---|---|---|---|
| rocket-1c | 9.8 | 836 tasks | 1,024 |
| largeboom-1c | 10.3 | **795** | 1,024 |
| megaboom-1c | 10.0 | 819 | 1,024 |
| gemmini-64 | 8.4 | 975 | 1,024 |

On largeboom roughly 22% of task slots are unreachable.

### Why they trade against each other

`avgArgsPerTask x tasksPerTile` is the pool size, so these are the same URAM:

```
1024 slots x 8 avgArgs = 8,192 words
2048 slots x 4 avgArgs = 8,192 words
```

That swap rescued rocket-32c and largeboom-8c, which were hitting the **slot**
limit (a supernode of 1,117 tasks against 1,024 ids).  It costs more BRAM, since
`firstArgIdxMem` and friends double.  It does nothing for radiance or gemmini,
whose problem is the pool itself.

### Allocation is not passive

`register_alloc` tries to rescue an over-budget tile by **spilling** -- values
produced *and* consumed by tasks on the same tile need not occupy an argument
slot.  The assertion only fires once every task is down to one register:

```python
if nr <= 1:
    print(f"[claude] ALLOC FAIL tile={tid} tileRegs={tot} numArgsPerTile=...")
```

So a failure here means the demand is irreducible after every available relief,
not that the mapper chose badly.

---

## 4. MACHINE constraints

| | |
|---|---|
| `tiles` = 68 per device | FPGA floorplan (34 `tilePairs`, `68t_pairs` pblock map), not a parameter |
| `coresPerTile` = 4 | |
| **<= 8 devices** | `RoutingInfo` (`DeviceId selfId` + `Vector#(NumDevices, DeviceId)`) must fit ONE `Bit#(32)` SIP register, Tile.bsv:191.  8 devices needs 27 bits; 16 needs 68 and bsc fails with T0063 |
| **devices must be a power of 2** | the host computes `LOG2_MAX_DEVICES = (devices-1).bit_length()` and wires 2^ceil links while the BSV instantiates `NumDevices`, so 6 devices leaves tx6/tx7 unconnected |

---

## 5. What actually blocked each design

| design | tasks | what bit | fixable by more FPGAs? |
|---|---|---|---|
| rocket21-1c/8c/16c/24c | 4.8k - 68.6k | nothing | - |
| rocket21-32c | 91.1k | task **slots** (supernode 1,117 > 1,024) | yes, or rebalance to 2048x4 |
| largeboom-1c | 30.0k | nothing | - |
| largeboom-8c | 225.2k | task **slots** | yes, 8 devices + 2048x4 |
| largeboom-16c | 447.7k | **> 8 FPGAs** | no -- architectural ceiling |
| megaboom-1c | 49.0k | nothing | - |
| **gemmini-64** | 98.1k | **arg pool**: supernode 15,442 vs 8,192 (1.89x) | **no** |
| gemmini-128 | 314.9k | per-task limits need the aggressive passes; not yet mapped | - |
| **radiance** | 129.4k | **arg pool**: supernode 38,128 vs 8,192 (4.65x) | **no** |

For the two blocked designs the fix is to grow the tile or shrink the blob:

```
gemmini-64 : avgArgsPerTask 8 -> 16     (1.89x)
radiance   : avgArgsPerTask 8 -> 40     (4.65x)
```

Both are pure URAM cost, doubled by the sub-cycle buffering, and both need a
fresh Lotus RTL build.  The alternative is an RTL change on your side: **banking
one SRAM into N independent arrays splits the supernode into N placeable
pieces**.  Note that *increasing* SRAM size does the opposite -- more tasks
touch one array, so the blob grows.

---

## 6. Reading the diagnostics

| message | stage | meaning |
|---|---|---|
| `over limit : N` (N > 0) | emit | N tasks exceed 15 arg registers; the C++ will not map |
| `regs/task : max 16` | emit | worst task's register cost |
| `Number of tasks in the original dataflow graph: N` | lotus_exec | post-emit task count |
| `OVERFLOW tile=(d,t) tileRegs=X numArgsPerTile=8192` | register_alloc | tile `t` on device `d` needs X words |
| `worst tiles: [(X, (d,t)), ...] tilesOverBudget=K` | register_alloc | K tiles over; compare across device counts to tell supernode from imbalance |
| `AssertionError: Should have found an alloc` | register_alloc | spilling exhausted, demand irreducible |
| `Mem communication has to be same tile` | post-mapping | co-location violated (should never fire) |
| `bsc error T0063` | build | too many devices for the `Bit#(32)` RoutingInfo |

**Diagnostic trick:** to tell an unsplittable supernode from ordinary load
imbalance, build the same design at two device counts and compare the
`worst tiles` line.  A supernode reproduces its demand exactly; imbalance
spreads out.

---

## 7. The gap worth closing

All the information needed to size a build is available immediately after the
task graph is read -- the union-find blobs and their register demands are
computed before any tile is chosen.  Today that only surfaces as an assertion
an hour into a build.  A sizing pass could print, up front:

```
tasks 98,115 -> min 2 devices by slots
largest memory supernode: 15,442 regs -> needs avgArgsPerTask >= 16
=> build with --devices=2 --avgArgsPerTask=16
```

turning the current guess-build-read-error-retry loop into one calculation.

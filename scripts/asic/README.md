# Lotus ASIC preparation and area estimation

This is a separate branch of the existing RTL build. It consumes raw Bluespec
Verilog from `build/<configuration>/hdl/bsv`, before FPGA postprocessing.
It does not modify the FPGA export, source BSV, or upstream ASAP7 repositories.

## Run

For the existing 64-tile, 4-core/tile, TPT4096, L2-128-KiB elaboration:

```bash
cd /home/ubuntu/lotus
python3 scripts/asic/run.py --pdk-root /home/ubuntu/asap7_pdk
```

The default output is `build/fast64t4096e/asic/`. The preparation command does
not recompile BSV; it uses the existing raw elaboration. To elaborate and
prepare through SCons instead:

```bash
PATH=/home/ubuntu/tools/bsc-2024.01-ubuntu-24.04/bin:$PATH \
  scons --cfg=fast --tiles=64 --tasksPerTile=4096 asic-tile
```

That target writes `build/fast64t4096e/asic-reference/`. `run.py` separately
performs library extraction and area estimation. Its `--build-dir`, `--out`,
`--bsc-lib`, `--sv2v`, and `--yosys` options override local defaults.
`--prepare-only` skips technology mapping.

## Upstream libraries: read-only

`/home/ubuntu/asap7_pdk` contains three independent Git checkouts:

- `asap7_pdk_r1p7`: https://github.com/The-OpenROAD-Project/asap7_pdk_r1p7
- `asap7sc7p5t_28`: https://github.com/The-OpenROAD-Project/asap7sc7p5t_28
- `asap7_sram_0p0`: https://github.com/The-OpenROAD-Project/asap7_sram_0p0

`run.py` checks their origins, commits, and clean status before and after use.
It records provenance and archive hashes in the output directory. It extracts
the RVT/TT INVBUF, SIMPLE, AO, OA, and SEQ Liberty archives into
`<output>/derived_libraries`, never into the upstream repositories.
The combined library is also a derived build artifact.

## Two deliberately different memory views

### Functional preparation (`filelist.f`)

- Preserves generated active-low reset ports and reset branches.
- Adds reset connections to ASIC support modules.
- Uses original generic BSC libraries, not reset-stripped FPGA copies.
- Disables arbitrary BSC simulation initial blocks with
  `BSV_NO_INITIAL_BLOCKS`; no FPGA power-up initialization is required.
- Replaces FPGA inference wrappers with synthesizable reference memories.
- Initializes SRAM arrays by sequential writes, not resettable SRAM bits.
- Keeps asynchronous multi-read `XRegFile` storage as standard-cell logic.
- Adds `mkTileAsic`, with the tile's external ports plus `INIT_DONE`.

Reset is synchronous and active-low: drive `RST_N=0` for at least two rising
clock edges. After release, memory scrubbers run while the tile is held in
reset. `INIT_DONE` rises after 32769 clocks for this configuration. Requests
are gated during startup; outgoing valid/credit/SIP signals are suppressed.
An external system must wait for `INIT_DONE` before issuing transactions.
Warm reset clears memories again and discards ongoing work.

The SRAM reference supports the modes, masks, asymmetry and latencies used by
this tile. Cross-port overlapping accesses involving a write are rejected in
simulation because the original wrapper does not universally guarantee their
behavior. This conservative check needs investigation if a workload triggers
it; it is not evidence that every such access is invalid in the original FPGA.

This is a functional reference backend, not an ASAP7 SRAM implementation.
Do not use its flop-mapped storage area as the SRAM estimate.

### Logic-only synthesis (`synthesis_filelist.f`)

The agreed estimation method replaces `XRAM1`, `XRAM2`, and `XRAM2BE` with
opaque blackboxes, keeping the original logical interfaces and surrounding
logic. Synthesis applies `keep` to SRAM instances. Their read outputs are
unknown to optimization, so the logic consuming those outputs cannot be
constant-folded based on SRAM contents.

The mapped netlist is checked for exactly:

| SRAM wrapper | Instances per tile |
|---|---:|
| XRAM1 | 1 |
| XRAM2 | 16 |
| XRAM2BE | 8 |

The estimator also checks that memory outputs remain connected to nets and
rejects unmapped non-SRAM hardware. Yosys `$scopeinfo` entries are metadata,
not hardware cells. The 48 `XRegFile` instances are included in standard-cell
area; they are not counted again as SRAM.

The logic netlist retains unresolved SRAM instances intentionally. It is
synthesizable logic with explicit memory boundaries, not a complete tapeout
netlist or a functionally implemented single-port-to-dual-port conversion.

## SRAM area method

The public ASAP7 library is a fixed macro catalog, not a general dual-port
memory compiler. `estimate.py` selects the lowest-area rectangular tiling of
available macros for each logical SRAM:

```text
macros per instance = ceil(logical depth / macro depth)
                   × ceil(logical width / macro width)
```

It uses `rows × column-mux` as depth and the published Liberty cell area.
No implicit bit packing, port replication, or arbitrary area multiplier is
applied. The default single-port proxy factor is 1.0. An explicit
`--sram-area-factor` permits sensitivity analysis; it is not a characterized
dual-port area model.

Reports distinguish:

- Mapped standard-cell logic area.
- Single-port SRAM capacity proxy area and selected macro counts.
- Any explicitly requested SRAM factor.
- Their combined estimate.

Excluded costs: internal SRAM initialization, banking/mask/multi-port adapter
logic; placement/clock-tree/routing overhead; system interconnect outside the
tile; external memory PHYs/controllers and IO. The top startup counter is
included, but per-SRAM scrubbers are inside the blackboxed boundary. The run is
area-oriented and does not establish timing closure at 380 MHz.

## Outputs

| Artifact | Meaning |
|---|---|
| `rtl/`, `filelist.f` | Reset-aware functional tile with reference memories |
| `synthesis_filelist.f` | Explicit SRAM blackbox synthesis view |
| `manifest.json` | Source hashes, hierarchy multiplicities, memory inventory |
| `pdk_provenance.json` | Public repository commits and library archive hashes |
| `area_input.v` | Lowered Verilog for logic-only synthesis |
| `mapped_logic.v` | Standard-cell mapped logic with SRAM blackboxes |
| `mapped_logic.json` | Netlist used to verify memory retention and count cells |
| `sram_estimate.json` | Per-memory macro choice, padding, multiplicity and area |
| `area_summary.json` | Logic area + explicitly labeled SRAM proxy |
| `area.log`, `area.ys` | Reproducible synthesis command stream and log |

## Verification

The `tests/memory_tb.sv` test covers initialization, masked writes, read-first
and write-first behavior, output latency, asymmetric ports, and warm reset.
`tests/tile_reset.cpp` checks full-tile startup gating and repeated reset for
the TPT4096 configuration. Neither is a complete Lotus workload regression.

Example commands (requires Verilator and a C++ compiler):

```bash
verilator --binary --timing --assert -j 4 --top-module memory_tb \
  --Mdir /tmp/lotus_asic_memory_test scripts/asic/rtl/memory_reference.sv \
  scripts/asic/tests/memory_tb.sv
/tmp/lotus_asic_memory_test/Vmemory_tb

verilator --cc --exe --build --no-timing --assert -j 4 -Wno-STMTDLY \
  --top-module mkTileAsic --Mdir /tmp/lotus_asic_tile_test \
  -f build/fast64t4096e/asic/filelist.f \
  /home/ubuntu/lotus/scripts/asic/tests/tile_reset.cpp
/tmp/lotus_asic_tile_test/VmkTileAsic
```

`check.py` additionally lowers the functional view and runs Yosys process and
structural checks without mapping the SRAM arrays to flops. `run.py` runs
structural checks on the actual mapped logic view.

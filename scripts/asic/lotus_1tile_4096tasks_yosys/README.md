# Lotus: one tile, 4096 tasks — Yosys 1.3 ns results

The existing `build/hammer-native-1.3ns` run reports **47,527.91316 µm²**
of standard-cell logic for one `mkTile`, using **477,663 standard cells**.
Adding the separately modeled **294,944.9148 µm²** of SRAM gives a combined
estimate of **342,472.82796 µm² (0.34247282796 mm²) per tile**.
The SRAM estimate is uncalibrated, and this sum is not a placed tile footprint.

| Metric | Value |
|---|---:|
| Logic area | 47,527.91316 µm² |
| Standard cells | 477,663 |
| Retained logical SRAM instances | 25: 1 XRAM1, 16 XRAM2, 8 XRAM2BE |
| Allocated SRAM macros / unique model configurations | 108 / 15 |
| SRAM area, uncalibrated | 294,944.9148 µm² |
| Combined area estimate | 342,472.82796 µm² |
| Synthesis target | 1.3 ns; ABC delay target 1300 ps |
| Worst reported ABC partition delay | 1300.2 ps |

The delay is an **ABC hierarchy-partition measurement**, not full-design
setup slack. No full STA, SRAM timing arcs, explicit driver/load budgets,
or routing parasitics were included. Timing closure is not established.

## Configuration and scope

This is one tile with **4 cores and 4096 tasks**, elaborated in the
`fast64t4096e` **64-tile system context**. The context determines global
widths; it does not multiply the reported tile area by 64. L2 capacity is
128 KiB across two banks. [config.json](config.json) records all numeric
elaboration defines and the synthesis target.

The flow uses Yosys 0.62 (git `7326bb7d6`), Hammer 1.2.0 with the recorded
Yosys backend patch, and ASAP7 v28 RVT TT at 0.7 V and 25 °C. Native 1×
Liberty areas are checked against LEF footprints. Logic includes XRegFile
and standard-cell storage outside XRAM boundaries. FPGA power-up initialization
is disabled; no additional ASIC startup/reset circuitry is included.
SRAM adapters, placement whitespace, clock-tree synthesis, routing, and
inter-tile area are outside this estimate.

## Shared SRAM evidence

The existing [SRAM inventory and results](../lotus_1tile_4096tasks/sram_result.json)
were archived from this same Yosys build when attaching SRAM area to the
Genus report. This archive references that evidence without duplicating it.
The inventory, allocation policy, and raw RTL hashes match this build exactly.
See the [macro accounting](../lotus_1tile_4096tasks/sram_macros.csv) and
[FN-CACTI methodology](../FNCACTI.md).

The inventory contains 4,033,664 logical bits and 4,407,296 allocated bits
(373,632 padding bits). FN-CACTI uses 14 nm FinFET devices with 7 nm ASAP7
wires at 0.7 V and 300 K. Its internal optimization minimizes area and
does not impose a 1.3 ns SRAM timing constraint.

## Genus comparison

| Metric | [Genus](../lotus_1tile_4096tasks/README.md) | Yosys |
|---|---:|---:|
| Target period | 1.0 ns | 1.3 ns |
| Logic area, µm² | 28,362.9114 | 47,527.91316 |
| Standard cells | 197,099 | 477,663 |
| Shared SRAM estimate, µm² | 294,944.9148 | 294,944.9148 |
| Combined estimate, mm² | 0.3233078262 | 0.34247282796 |

These are separate runs with different timing targets and independently
elaborated RTL whose hashes differ. They do not isolate the effect of the
synthesis backend. Genus reports synthesis setup slack; Yosys reports ABC
partition delays. Those timing measurements are not interchangeable.
The original Genus memory inventory remains unavailable for an exact comparison.

## Archived evidence and validation

- [result.json](result.json) and [result.csv](result.csv): logic, SRAM,
  combined area, timing scope, tools, and validation results.
- [cell_breakdown.csv](cell_breakdown.csv): flattened standard-cell counts
  and native Liberty area products, summing to the logic total.
- [provenance.json](provenance.json): source/output hashes, PDK revision,
  shared SRAM references, and archive checksums.
- [Original summary](reports/hammer_summary.json),
  [mapped statistics](reports/mapped_stats.json),
  [synthesis statistics](reports/synthesis_statistics.txt), and
  [structural report](reports/synthesis_check.rpt): copies from the existing run.
- [Synthesis log excerpt](reports/synthesis_excerpt.txt): tool version and
  ABC delays, with original line numbers and the full log's SHA-256.
- [Fresh validation](reports/revalidation.txt) and
  [fresh statistics](reports/revalidated_stats.json): the existing mapped
  netlist reloaded and checked in a temporary directory during archival.
- [Design configuration](reports/design.yml), [clock intent](reports/clock.sdc),
  [synthesis script](reports/syn.tcl), and
  [PDK/input fingerprints](reports/pdk_provenance.json): original run inputs.

Archival validation checked all 30 recorded synthesis-input file hashes,
raw RTL fingerprints, the clean PDK revision, and native Liberty/LEF area
units. Reloading the mapped netlist passed hierarchy and structural checks,
preserved SRAM counts by type, and reproduced the recorded logic area and
standard-cell count. An independent Liberty-area sum agreed with Yosys.
All 15 shared SRAM configurations and outputs passed hash checks, input
regeneration, and output parsing. This checks accounting and retention by
type, not functional equivalence or physical implementation.

The original build files were preserved byte-for-byte. Full synthesis and
FN-CACTI were not rerun to create this archive. The original synthesis-time
Lotus commit was not recorded; `archive_base_commit` identifies the repository
state used to archive results, not the state that originally synthesized them.
Large mapped netlists, generated RTL, and library copies remain in ignored
build/dependency directories. Absolute paths in copied reports describe the
original environment; archive-relative references are provided in provenance.

## Reproduce or revalidate

Use the environment and patched Hammer setup in [the ASIC README](../README.md).
From the repository root, with the original raw BSC RTL available:

```bash
python scripts/asic/hammer_syn.py --tool yosys \
  --build-dir build/fast64t4096e --out build/hammer-yosys-1.3ns-reproduce \
  --clock-period-ns 1.3
```

The command uses the flow's default local Yosys, BSC, and PDK paths; supply
`--yosys`, `--bsc-lib`, and `--pdk-root` if those installations differ.
To revalidate the original mapped netlist without resynthesizing:

```bash
python scripts/asic/hammer_syn.py --out build/hammer-native-1.3ns --report-only
```

`--report-only` regenerates the local validation reports and summary. The
tracked copies here preserve the original evidence. To recompute SRAM for
a newly synthesized build, run `scripts/asic/fncacti.py --manifest` against
that build's manifest using the installed model described in FNCACTI.md.

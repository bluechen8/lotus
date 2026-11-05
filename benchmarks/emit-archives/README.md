# Pre-generated task-graph emits for the paper designs

One `.tar.xz` per design, holding the `rtl2lotus` output that the Lotus build
consumes: `gen<design>.cpp`, `<design>.h` and `wide.h`.

These let you rebuild the `Lotus_Paper_Result/main_res` binaries **without
re-running `rtl2lotus` over the DUT RTL** (which needs the ~34 GB of design
directories that are not in this repo).

| archive | design | extracted | compressed |
|---|---|---:|---:|
| `rkt256.tar.xz` | rocket-1c | 7.9 MB | 0.34 MB |
| `rkt8_256.tar.xz` | rocket-8c | 33.0 MB | 0.88 MB |
| `rkt16_256.tar.xz` | rocket-16c | 61.7 MB | 1.51 MB |
| `rkt24_256.tar.xz` | rocket-24c | 89.2 MB | 2.08 MB |
| `rkt32_256.tar.xz` | rocket-32c | 118.0 MB | 2.70 MB |
| `lb1_256.tar.xz` | largeboom-1c | 51.1 MB | 1.21 MB |
| `mb1_256.tar.xz` | megaboom-1c | 79.0 MB | 1.66 MB |
| `gm64_ms.tar.xz` | gemmini-64 | 137.2 MB | 2.14 MB |
| | **total** | **577.0 MB** | **12.5 MB** |

They compress 23-64x because the emitted C++ is machine-generated and highly
repetitive. `genrkt32_256.cpp` (110 MB) and `gengm64_ms.cpp` (124 MB) both
exceed GitHub's 100 MB per-file hard limit uncompressed, which is why they are
stored this way.

`ntt2048` is not here: `benchmarks/ntt/` is a hand-written generator already in
the repo, and its emit is produced at build time from `--nttSize=2048`.

## Use

```sh
cd benchmarks
for f in emit-archives/*.tar.xz; do tar -xf "$f"; done
```

Each extracts to `benchmarks/<design>/`, which is where SConscript expects it.
Then build, e.g.:

```sh
PYTHONHASHSEED=0 PATOH_SEED=1 scons build/fast64t4096e/rkt256__1u_nc.vl \
    --cfg=fast --tiles=64 --tasksPerTile=4096 --vlThreads=16 --vlJobs=16 -j24
```

## What is NOT included

`<design>_sim.h` (~1-1.3 GB each) is deliberately excluded. It is the baseline
non-Lotus C++ simulator header, used only on the `isBaseline` build path, and
is not needed for any Lotus result.

Verified 2026-11-05: `rkt256.tar.xz` extracts byte-identically to both the
source tree and `Lotus_Paper_Result/main_res/tile_64/rocket-1c/emit/`.

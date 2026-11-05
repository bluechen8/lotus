#!/usr/bin/env bash
# Verilog -> Lotus task-dataflow DSL.
#
#   build_lotus.sh <design.v> <TopModule> <outdir> [extra.v ...]
#
# Route C: yosys rewrites ONLY the modules that carry an asynchronous reset,
# and those are spliced back into the original RTL.  Running the whole design
# through yosys also works, but `write_verilog` always emits memory writes one
# bit at a time regardless of pass order, which doubles the generated code; the
# async-reset modules contain no memories, so the splice avoids that entirely.
set -euo pipefail

RTL=$1; TOP=$2; OUT=$3; shift 3
EXTRA=("$@")
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
YOSYS=${YOSYS:-/home/ubuntu/yosys-062/yosys}
export VERILATOR_ROOT=${VERILATOR_ROOT:-/home/ubuntu/lotus/ext/verilator}
export PATH=$VERILATOR_ROOT/bin:$PATH

WORK=$OUT/.work
mkdir -p "$WORK" "$OUT"
say() { printf '\n== %s ==\n' "$*"; }

say "1/4  yosys: proc + async2sync"
{ echo "read_verilog -DSYNTHESIS -sv $RTL ${EXTRA[*]:-}"
  echo "hierarchy -top $TOP -libdir $(dirname "$RTL")"
  echo "proc"
  echo "async2sync"
  echo "write_verilog -noattr $WORK/yosys_full.v"
} > "$WORK/a2s.ys"
"$YOSYS" -q -s "$WORK/a2s.ys"

say "2/4  splice back only the async-reset modules"
python3 "$HERE/a2s_splice.py" "$RTL" "$WORK/yosys_full.v" "$WORK/${TOP}_a2s.v"

left=$(grep -cE 'posedge[[:space:]]+[A-Za-z_0-9]+[[:space:]]+or[[:space:]]+posedge' "$WORK/${TOP}_a2s.v" || true)
blast=$(grep -cE '^ +[A-Za-z_0-9]+\[[^]]+\]\[[0-9]+:[0-9]+\] <=' "$WORK/${TOP}_a2s.v" || true)
echo "  async resets remaining      : $left   (must be 0)"
echo "  bit-blasted memory writes   : $blast   (must be 0)"
[ "$left" -eq 0 ] && [ "$blast" -eq 0 ] || { echo "  SPLICE CHECK FAILED"; exit 1; }

say "3/4  verilator elaboration"
# NOTE(claude): --max-num-width matches the SpMV Sim baseline flags.  Designs
# from 16 cores up contain >65536-bit constants (e.g. 65551'h0) which the
# default limit rejects.
verilator --xml-only --top-module "$TOP" -Wno-fatal --unroll-count 20000 --max-num-width 1048576 \
          --Mdir "$WORK/xml" "$WORK/${TOP}_a2s.v" "${EXTRA[@]}" > "$WORK/verilator.log" 2>&1 \
  || { tail -20 "$WORK/verilator.log"; exit 1; }

say "4/4  emit the Lotus DSL"
python3 "$HERE/vl2lotus2.py" "$WORK/xml/V$TOP.xml" "$TOP" "$OUT/$TOP"
cp "$HERE/gen/wide.h" "$OUT/wide.h"

say "output"
ls -1 "$OUT" | sed 's/^/  /'
echo
wc -l "$OUT"/*.h "$OUT"/*.cpp | sed 's/^/  /'

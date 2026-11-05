#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# SpMV_Sim_Lotus -- provision build dependencies.
#
# What scons does for you:  on first run it clones and builds everything under
# ext/ (minispec, riscv32 toolchain, spike, riscv-pk, Lotus LLVM, verilator,
# PaToH). The version pins below are read straight out of SConstruct, so this
# script does NOT re-specify them -- it installs what scons cannot, then calls
# scons to do the rest.
#
# What scons does NOT do:  system packages, the Bluespec compiler (bsc), and
# -- only if you intend to run rtl2lotus -- yosys and an RV64 toolchain.
#
# Usage:
#   ./setup.sh            system packages + bsc + ext/   (the usual case)
#   ./setup.sh --rtl2lotus   also yosys + RV64 toolchain
#   ./setup.sh --check    verify an existing install, change nothing
#
# Budget ~35 GB of disk and 1-2 h of wall clock for ext/ on a first run;
# LLVM and the RISC-V toolchain dominate.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

BSC_VER=2024.01
BSC_DIST=bsc-${BSC_VER}-ubuntu-24.04          # match your distro
TOOLS=${TOOLS:-$HOME/tools}
WANT_RTL2LOTUS=0; CHECK_ONLY=0
for a in "$@"; do
  case "$a" in
    --rtl2lotus) WANT_RTL2LOTUS=1 ;;
    --check)     CHECK_ONLY=1 ;;
    -h|--help)   sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

say(){ printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ok(){  printf '  \033[32mOK\033[0m   %s\n' "$*"; }
bad(){ printf '  \033[31mMISS\033[0m %s\n' "$*"; }

# ---------------------------------------------------------------------------
check() {
  local rc=0
  say "Checking toolchain"
  if command -v bsc >/dev/null 2>&1 || [ -x "$TOOLS/$BSC_DIST/bin/bsc" ]; then
    ok "bsc        $(${TOOLS}/${BSC_DIST}/bin/bsc -v 2>/dev/null | head -1 || bsc -v 2>/dev/null | head -1)"
  else bad "bsc (Bluespec compiler) -- see https://github.com/B-Lang-org/bsc/releases"; rc=1; fi

  if [ -x ext/verilator/bin/verilator ]; then
    v=$(ext/verilator/bin/verilator --version 2>/dev/null)
    ok "verilator  $v"
    case "$v" in *4.228*) ;; *) echo "       ^ WARNING: expected 4.228; SConstruct pins v4.228 and --vlOptFast assumes its OPT_FAST=-Os default" ;; esac
  else bad "ext/verilator"; rc=1; fi

  for p in ext/riscv_toolchain/bin/riscv32-unknown-elf-gcc ext/lotus_llvm/bin/clang \
           ext/minispec/msc ext/spike/bin/spike; do
    [ -x "$p" ] && ok "$(basename $p)" || { bad "$p"; rc=1; }
  done
  [ -d ext/patoh ] && ok "patoh" || { bad "ext/patoh"; rc=1; }

  if [ "$WANT_RTL2LOTUS" = 1 ]; then
    command -v yosys >/dev/null 2>&1 || [ -x "${YOSYS:-}" ] \
      && ok "yosys" || { bad "yosys (rtl2lotus only; set \$YOSYS or put it on PATH)"; rc=1; }
    command -v riscv64-unknown-elf-objcopy >/dev/null 2>&1 \
      && ok "rv64 objcopy" || { bad "riscv64-unknown-elf-objcopy (rtl2lotus workload images only)"; rc=1; }
  fi
  return $rc
}

if [ "$CHECK_ONLY" = 1 ]; then check && { say "All good."; exit 0; } || { say "Missing pieces above."; exit 1; }; fi

# ---------------------------------------------------------------------------
say "1/4  System packages (sudo apt)"
PKGS="git build-essential python3 python3-pip scons cmake openjdk-17-jdk pkg-config
uuid-dev device-tree-compiler libboost-dev libboost-regex-dev libboost-system-dev
ninja-build lld autoconf automake autotools-dev curl python3-tomli libmpc-dev
libmpfr-dev libgmp-dev gawk bison flex texinfo gperf libtool patchutils bc
zlib1g-dev libexpat-dev libglib2.0-dev libslirp-dev libncurses-dev
python3-networkx python3-pydot python3-sortedcontainers xz-utils"
if [ "$WANT_RTL2LOTUS" = 1 ]; then PKGS="$PKGS yosys"; fi
if command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo apt-get install -y $PKGS
else
  echo "  not a Debian/Ubuntu system -- install the equivalents of:"; echo "$PKGS" | tr '\n' ' '; echo
fi

# ---------------------------------------------------------------------------
say "2/4  Bluespec compiler ${BSC_VER}  (scons does NOT build this)"
if [ -x "$TOOLS/$BSC_DIST/bin/bsc" ]; then
  ok "already at $TOOLS/$BSC_DIST"
else
  mkdir -p "$TOOLS" && cd "$TOOLS"
  URL="https://github.com/B-Lang-org/bsc/releases/download/${BSC_VER}/${BSC_DIST}.tar.gz"
  echo "  fetching $URL"
  curl -fL "$URL" -o "${BSC_DIST}.tar.gz"
  tar xf "${BSC_DIST}.tar.gz" && rm -f "${BSC_DIST}.tar.gz"
  cd - >/dev/null
  ok "installed to $TOOLS/$BSC_DIST"
fi
export PATH="$TOOLS/$BSC_DIST/bin:$PATH"

# ---------------------------------------------------------------------------
say "3/4  ext/  (scons clones + builds; ~35 GB, 1-2 h on a first run)"
echo "  pins live in SConstruct, not here:"
grep -oE 'buildExtSw\("[^"]+"' SConstruct | sed 's/buildExtSw("/    - /; s/"$//'
echo "    verilator v4.228 | llvmorg-21.1.4 | riscv-gnu-toolchain 2026.06.06"
scons --help >/dev/null 2>&1 || true     # triggers the ext/ builders
scons -j"$(nproc)" build/serial/adder__1u_nc.vl --cfg=serial || {
  echo "  NOTE: the smoke target failed, but ext/ may still have built." ; }

# ---------------------------------------------------------------------------
say "4/4  Verify"
check || true

cat <<EOF

Next:
  # paper designs, without needing the 34 GB of DUT RTL
  cd benchmarks && for f in emit-archives/*.tar.xz; do tar -xf "\$f"; done && cd ..
  PYTHONHASHSEED=0 PATOH_SEED=1 scons build/fast64t4096e/rkt256__1u_nc.vl \\
      --cfg=fast --tiles=64 --tasksPerTile=4096 --vlThreads=16 --vlJobs=16 -j\$(nproc)

  export PATH="$TOOLS/$BSC_DIST/bin:\$PATH"    # add to your shell rc

See BUILD_AND_RUN.md for the full workflow, including bringing up new RTL.
EOF

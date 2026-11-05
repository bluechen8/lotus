#!/usr/bin/env python3
"""Prepare one ASIC tile from raw BSC output; never modify FPGA artifacts."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SUPPORT = {"CreditFIFO", "NonBlockingPipe", "ShiftRegister", "RegWithReset"}
MEMORIES = {"XRAM1", "XRAM2", "XRAM2BE"}
LIBS = {"FIFO1", "FIFO2", "FIFO10", "FIFO20", "FIFOL1", "SizedFIFO", "SizedFIFO0", "Counter", "RevertReg"}
INSTANCE = re.compile(r"^  (\w+)\s+(?:#\((.*?)\)\s*)?(\w+)\(", re.M | re.S)

def clean(text):
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)

def guard_simulation(text):
    # sv2v removes comments, including synthesis translate directives. Express
    # those boundaries in the preprocessor before lowering to plain Verilog.
    return re.sub(r"(//\s*synopsys translate_off)(.*?)(//\s*synopsys translate_on)",
        r"\1\n`ifndef SYNTHESIS\2\n`endif\n\3", text, flags=re.S)

def instances(text):
    return list(INSTANCE.finditer(clean(text)))

def integer(value):
    value = value.strip()
    if value.isdigit():
        return int(value)
    m = re.fullmatch(r"\d+'([dhb])([0-9a-fA-F]+)", value)
    if not m:
        raise ValueError(f"Unsupported numeric parameter: {value}")
    return int(m[2], {"d":10,"h":16,"b":2}[m[1]])

def prepare(build, out, bsc_lib, backend="reference", macro_dir=None):
    raw = build / "hdl/bsv"
    if out.exists() and any(out.iterdir()) and not (out / "manifest.json").is_file():
        raise ValueError(f"Refusing to overwrite unrecognized directory {out}")
    modules = {}
    def visit(name):
        if name in modules:
            return
        text = (raw / (name + ".v")).read_text()
        if "Postprocessed initial values" in text or "wire RST_N =" in text:
            raise ValueError(f"{name}: expected raw reset-preserving BSC output")
        if not re.search(r"input\s+RST_N\s*;", text):
            raise ValueError(f"{name}: missing reset port")
        modules[name] = text
        for m in instances(text):
            if m[1].startswith("mk"):
                visit(m[1])
            elif m[1] not in SUPPORT | MEMORIES | LIBS | {"XRegFile"}:
                raise ValueError(f"Unsupported leaf {m[1]} in {name}; add an explicit ASIC implementation")
    visit("mkTile")
    counts = Counter()
    def count(name, n):
        counts[name] += n
        for m in instances(modules[name]):
            if m[1] in modules:
                count(m[1], n)
    count("mkTile", 1)
    inventory = []
    lib_names = set()
    for name, text in modules.items():
        for m in instances(text):
            if m[1] in LIBS:
                lib_names.add(m[1])
            if m[1] in MEMORIES | {"XRegFile"}:
                params = {k:integer(v) for k,v in re.findall(
                    r"\.(ADDR_WIDTH|DATA_WIDTH|NUM_WORDS|READ_LATENCY|LOG_RATIOB|CHUNK_SIZE|MODEA|MODEB|MODE)\(([^()]*)\)", m[2])}
                params.setdefault("NUM_WORDS", 2**params["ADDR_WIDTH"])
                inventory.append(dict(module=name, instance=m[3], type=m[1],
                    multiplicity=counts[name], parameters=params,
                    raw_bits=params["NUM_WORDS"]*params["DATA_WIDTH"]))
    startup = max(x["parameters"]["NUM_WORDS"] for x in inventory if x["type"] in MEMORIES) + 1
    if backend != "reference":
        raise ValueError("Preparation uses functional reference memories. Use estimate.py for explicitly blackboxed ASAP7 area estimation.")
    out.mkdir(parents=True, exist_ok=True)
    rtl = out / "rtl"
    rtl.mkdir(exist_ok=True)
    written = []
    def write(name, text):
        dest=rtl/name
        dest.write_text(text)
        written.append(dest)
    for name, text in modules.items():
        text = re.sub(r"(module\s+\w+\(CLK,)", r"\1 ASIC_MEM_RST_N,", text, count=1)
        text = text.replace("  input  CLK;", "  input ASIC_MEM_RST_N;\n  input  CLK;", 1)
        # BSC generated instances use named ports; fail above on unknown leaves.
        def wire_reset(m):
            typ=m[1]
            extra = ".ASIC_MEM_RST_N(ASIC_MEM_RST_N), " if typ in modules else (
                ".rst_n(ASIC_MEM_RST_N), " if typ in MEMORIES else
                ".rst_n(RST_N), " if typ in SUPPORT else "")
            return m[0]+extra
        text = INSTANCE.sub(wire_reset, text)
        text = re.sub(r"\(\*.*?\*\)", "", text, flags=re.S)
        write(name+".v", guard_simulation(text))
    for name in sorted(lib_names):
        # Generic unmodified BSC library, not Verilog.Vivado or postprocessed copies.
        text = (bsc_lib / "Verilog" / (name+".v")).read_text()
        text = re.sub(r"\(\*.*?\*\)", "", text, flags=re.S)
        write(name+".v", guard_simulation(text))
    write("support.sv", (HERE/"rtl/support.sv").read_text())
    write("memory_reference.sv", (HERE/"rtl/memory_reference.sv").read_text())
    blackboxes=[]
    memory_text=(HERE/"rtl/memory_reference.sv").read_text()
    for name in sorted(MEMORIES):
        header=re.search(r"module "+name+r"\b.*?\);",memory_text,re.S)[0]
        blackboxes.append("(* blackbox *)\n"+header+"\nendmodule\n")
    # Separate synthesis list: do not silently use blackboxes in simulation.
    blackbox_path=rtl/"memory_blackboxes.v"
    blackbox_path.write_text("// Area estimation ONLY: no functional SRAM implementation.\n"+"\n".join(blackboxes))
    # Preserve original non-ANSI port order/widths in a reset/startup wrapper.
    src = clean(modules["mkTile"])
    ports = re.search(r"module mkTile\((.*?)\);", src, re.S)[1]
    names = [x.strip() for x in ports.split(",")]
    decl = re.findall(r"^\s*(?:input|output)\s+(?:\[[^\]]+\]\s*)?\w+\s*;", src, re.M)
    connections=[]
    for n in names:
        if n=="RST_N": value="tile_rst_n"
        elif n.startswith("EN_"): value=f"({n} && INIT_DONE)"
        elif n=="sip_req": value="(INIT_DONE ? sip_req : 9'b0)"
        elif n.startswith("RDY_") or n.endswith("creditout") or n in {"sip_resp","tileEnablePerfCounters"}:
            value="inner_"+n
        else: value=n
        connections.append(f".{n}({value})")
    wrapper = "module mkTileAsic("+", ".join(names+["INIT_DONE"])+");\n" + "\n".join(d.strip() for d in decl)
    wrapper += f"\noutput INIT_DONE;\nlocalparam STARTUP_CYCLES={startup};\nreg [$clog2(STARTUP_CYCLES+1)-1:0] startup_count;\nreg ready;\n"
    wrapper += "always @(posedge CLK) begin\n if(!RST_N) begin startup_count<=0; ready<=0; end\n else if(!ready) begin\n if(startup_count==STARTUP_CYCLES-1) ready<=1;\n else startup_count<=startup_count+1'b1;\n end\nend\nassign INIT_DONE=RST_N && ready;\nwire tile_rst_n=INIT_DONE;\n"
    for d in decl:
        m=re.match(r"\s*output\s+(\[[^\]]+\]\s*)?(\w+)\s*;", d)
        if m and any(c.startswith(f".{m[2]}(inner_") for c in connections):
            n=m[2]; wrapper+=f"wire {m[1] or ''}inner_{n};\nassign {n}=INIT_DONE ? inner_{n} : '0;\n"
    wrapper += "mkTile tile(.ASIC_MEM_RST_N(RST_N),\n"+",\n".join(connections)+");\nendmodule\n"
    write("mkTileAsic.v", wrapper)
    # Both sim and synthesis disable BSC simulation-only arbitrary initial state.
    (out/"filelist.f").write_text("+define+BSV_NO_INITIAL_BLOCKS\n"+"\n".join(str(p) for p in written)+"\n")
    synth_files=[str(p) for p in written if p.name!="memory_reference.sv"]+[str(blackbox_path)]
    (out/"synthesis_filelist.f").write_text("+define+BSV_NO_INITIAL_BLOCKS\n+define+SYNTHESIS\n"+"\n".join(synth_files)+"\n")
    manifest=dict(top="mkTileAsic", memory_backend=backend, technology_mapped=False,
        startup_cycles=startup, reset="synchronous active-low; assert for >=2 rising CLK edges",
        source_build=str(build), memory_inventory=inventory,
        module_multiplicity=dict(counts), source_sha256={n:hashlib.sha256(t.encode()).hexdigest() for n,t in modules.items()},
        files=[str(p) for p in written], synthesis_files=synth_files,
        area_scope="XRAM storage and internal adaptation/clearing logic excluded; XRegFile maps to standard cells")
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    return manifest

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--bsc-lib", type=Path, required=True)
    p.add_argument("--memory-backend", choices=["reference","asap7"], default="reference")
    p.add_argument("--macro-dir", type=Path)
    a=p.parse_args()
    try:
        m=prepare(a.build_dir.resolve(),a.out.resolve(),a.bsc_lib.resolve(),a.memory_backend,a.macro_dir)
    except (ValueError,FileNotFoundError) as e:
        p.exit(2, f"ASIC preparation failed: {e}\n")
    print(f"Prepared {m['top']}: {a.out}; memory backend={m['memory_backend']}, startup={m['startup_cycles']} clocks")

if __name__=="__main__":
    main()

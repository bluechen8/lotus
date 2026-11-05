#!/usr/bin/env python3
"""Lower prepared SystemVerilog and run a structural synthesis check.

Keeps memories as memories: this is not standard-cell or SRAM technology mapping.
"""
import argparse
import json
from pathlib import Path
import subprocess

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path)
    p.add_argument("--sv2v",default="sv2v")
    p.add_argument("--yosys",default="yosys")
    a=p.parse_args()
    directory=a.directory.resolve()
    manifest=json.loads((directory/"manifest.json").read_text())
    with (directory/"synth.v").open("w") as out:
        subprocess.run([a.sv2v,"-DBSV_NO_INITIAL_BLOCKS","-DSYNTHESIS",*manifest["files"]],stdout=out,check=True)
    # Quoted Yosys paths are distinct from shell quoting; subprocess uses argv.
    quote=lambda path: json.dumps(str(path))
    script=(f"read_verilog {quote(directory/'synth.v')}\n"
        "hierarchy -check -top mkTileAsic\nproc\nopt_clean\ncheck -assert\n"
        "memory_collect\nstat\n"
        f"write_json {quote(directory/'synth.json')}\n")
    (directory/"check.ys").write_text(script)
    subprocess.run([a.yosys,"-Q","-T","-l",str(directory/"check.log"),"-s",str(directory/"check.ys")],check=True)

if __name__=="__main__":main()

#!/usr/bin/env python3
"""Map tile logic to ASAP7; separately estimate SRAM with 1RW macro tiling.

This intentionally does NOT implement dual-port SRAM using single-port SRAM.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess

def liberty_cells(text):
    # Partition at cell headers; areas occur in cell scope before pin blocks.
    starts=list(re.finditer(r'\bcell\s*\(\s*"?([^\s"()]+)"?\s*\)\s*\{',text))
    cells={}
    for i,m in enumerate(starts):
        body=text[m.end():starts[i+1].start() if i+1<len(starts) else len(text)]
        area=re.search(r'\barea\s*:\s*([0-9.eE+-]+)',body)
        if area:cells[m[1]]=float(area[1])
    return cells

def combine_libs(paths, out):
    # Preserve the first library's units/templates; insert full cell groups
    # from each other library. All supplied libraries must be same PVT/units.
    texts=[p.read_text() for p in paths]
    first=texts[0]
    at=first.rfind('}')
    extra=[]
    units=[]
    for text in texts:
        units.append(tuple(re.findall(r'(?:time_unit|voltage_unit|current_unit|capacitive_load_unit)\s*(?:\([^;]+\)|:\s*[^;]+);',text)))
    if any(u!=units[0] for u in units):
        raise ValueError('Liberty units differ; refusing to combine')
    # Carry cell groups and any missing templates into a derived build file;
    # upstream libraries are never changed.
    for text in texts[1:]:
        for m in re.finditer(r'\bcell\s*\([^)]*\)\s*\{',text):
            start=m.start(); depth=1; pos=m.end(); quote=False; escaped=False
            while depth:
                ch=text[pos];pos+=1
                if ch=='"' and not escaped:quote=not quote
                if not quote:
                    depth+=(ch=='{')-(ch=='}')
                escaped=(ch=='\\' and not escaped)
            extra.append(text[start:pos])
    # Also include templates missing in first library, by name.
    seen=set(re.findall(r'\b(?:lu_table_template|power_lut_template)\s*\(([^)]+)\)',first))
    for text in texts[1:]:
        for m in re.finditer(r'\b(?:lu_table_template|power_lut_template)\s*\(([^)]+)\)\s*\{',text):
            if m[1] in seen:continue
            seen.add(m[1]);depth=1;pos=m.end()
            while depth:
                depth+=(text[pos]=='{')-(text[pos]=='}');pos+=1
            extra.insert(0,text[m.start():pos])
    out.write_text(first[:at]+'\n'+'\n'.join(extra)+'\n'+first[at:])
    cells={}
    for text in texts:
        for name,area in liberty_cells(text).items():
            if name in cells:raise ValueError(f'Duplicate cell {name}')
            cells[name]=area
    return cells

def macro_catalog(directory):
    catalog=[]
    for p in sorted(directory.glob('srambank_*_6t122.lib')):
        m=re.fullmatch(r'srambank_(\d+)x(\d+)x(\d+)_6t122',p.stem)
        if not m:continue
        areas=liberty_cells(p.read_text())
        if p.stem not in areas or areas[p.stem]<=0:raise ValueError(f'Missing area: {p}')
        catalog.append(dict(name=p.stem,depth=int(m[1])*int(m[2]),width=int(m[3]),area_um2=areas[p.stem],source=str(p)))
    if not catalog:raise ValueError('No SRAM Liberty files with areas found')
    return catalog

def estimate_memories(inventory,catalog):
    result=[]
    for r in inventory:
        if not r['type'].startswith('XRAM'):continue
        p=r['parameters'];depth=p['NUM_WORDS'];width=p['DATA_WIDTH']
        # Direct rectangular tiling only: no hidden folding or invented ports.
        choices=[(math.ceil(depth/m['depth'])*math.ceil(width/m['width'])*m['area_um2'],m)
                 for m in catalog]
        area,m=min(choices,key=lambda x:(x[0],x[1]['name']))
        count=math.ceil(depth/m['depth'])*math.ceil(width/m['width'])
        result.append(dict(**r,macro=m['name'],macros_per_instance=count,
            total_macros=count*r['multiplicity'],area_um2=area*r['multiplicity'],
            physical_bits=count*m['depth']*m['width']*r['multiplicity'],
            note='Single-port capacity proxy; extra ports, masks and adapters not implemented'))
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory',type=Path)
    p.add_argument('--std-lib',type=Path,action='append',required=True)
    p.add_argument('--sram-lib-dir',type=Path,required=True)
    p.add_argument('--sv2v',default='sv2v');p.add_argument('--yosys',default='yosys')
    p.add_argument('--sram-area-factor',type=float,default=1.0,
        help='Explicit sensitivity factor only; not a characterized multi-port area')
    a=p.parse_args();d=a.directory.resolve();manifest=json.loads((d/'manifest.json').read_text())
    # A failed new run must not leave an apparently current successful report.
    (d/'area_summary.json').unlink(missing_ok=True)
    if a.sram_area_factor<1:raise ValueError('SRAM factor must be >=1')
    libs=[p.resolve() for p in a.std_lib]
    cells=combine_libs(libs,d/'combined.lib')
    memory=estimate_memories(manifest['memory_inventory'],macro_catalog(a.sram_lib_dir))
    (d/'sram_estimate.json').write_text(json.dumps(memory,indent=2)+'\n')
    with (d/'area_input.v').open('w') as f:
        subprocess.run([a.sv2v,'-DBSV_NO_INITIAL_BLOCKS','-DSYNTHESIS',*manifest['synthesis_files']],stdout=f,check=True)
    q=lambda path:json.dumps(str(path))
    script=f'''read_verilog {q(d/'area_input.v')}
hierarchy -check -top mkTileAsic
setattr -set keep 1 t:XRAM*
synth -top mkTileAsic -flatten -noabc
dfflibmap -liberty {q(d/'combined.lib')}
abc -liberty {q(d/'combined.lib')}
clean
read_liberty -lib -ignore_miss_func {q(d/'combined.lib')}
check -assert
stat -liberty {q(d/'combined.lib')}
write_verilog -noattr -noexpr {q(d/'mapped_logic.v')}
write_json {q(d/'mapped_logic.json')}
'''
    (d/'area.ys').write_text(script)
    subprocess.run([a.yosys,'-Q','-T','-l',str(d/'area.log'),'-s',str(d/'area.ys')],check=True)
    net=json.loads((d/'mapped_logic.json').read_text());top=net['modules']['mkTileAsic']
    actual=Counter(); logic_area=0; unmapped=[]
    for name,c in top['cells'].items():
        typ=c['type']
        if typ in {'XRAM1','XRAM2','XRAM2BE'}:
            actual[typ]+=1
            # Opaque outputs must remain wired, not replaced by constants.
            for port,conn in c['connections'].items():
                if port.startswith('dout') and not any(isinstance(bit,int) for bit in conn):
                    raise ValueError(f'Memory output lost: {name}.{port}')
        elif typ in cells:logic_area+=cells[typ]
        elif typ == '$scopeinfo':continue  # Yosys source/hierarchy metadata, no hardware
        else:unmapped.append((name,typ))
    expected=Counter()
    for r in memory:expected[r['type']]+=r['multiplicity']
    if actual!=expected:raise ValueError(f'SRAM instances changed: {actual} vs {expected}')
    if unmapped:raise ValueError(f'Unmapped non-SRAM cells: {unmapped[:20]}')
    base=sum(r['area_um2'] for r in memory); proxy=base*a.sram_area_factor
    report=dict(top='mkTileAsic',logic_area_um2=logic_area,
        single_port_sram_proxy_area_um2=base,sram_area_factor=a.sram_area_factor,
        adjusted_sram_proxy_area_um2=proxy,total_estimated_area_um2=logic_area+proxy,
        total_estimated_area_mm2=(logic_area+proxy)/1e6,
        retained_sram_instances=dict(actual),estimated_single_port_macro_count=sum(r['total_macros'] for r in memory),
        mapped_cells=sum(c['type'] in cells for c in top['cells'].values()),
        stdcell_libraries=[dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in libs],
        limitations=['Area-only synthesis; no timing closure or placement',
            'SRAM proxy does not implement multi-port or masked behavior',
            'Internal SRAM initialization, banking/mask/port adaptation cost excluded',
            'XRegFile is included in standard-cell logic area',
            'Outside-tile interconnect, PHYs, clock tree, IO and physical overhead excluded'])
    (d/'area_summary.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))

if __name__=='__main__':main()

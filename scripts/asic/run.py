#!/usr/bin/env python3
"""Prepare and estimate an ASIC tile using untouched local ASAP7 Git clones."""
import argparse
import ctypes as c
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
DEFAULT_PDK=Path('/home/ubuntu/asap7_pdk')

def git(path,*args):
    return subprocess.check_output(['git','-C',str(path),*args],text=True).strip()

def verify_pdk(root):
    result={}
    for name in ('asap7_pdk_r1p7','asap7sc7p5t_28','asap7_sram_0p0'):
        directory=root/name
        remote=git(directory,'remote','get-url','origin')
        if not remote.removesuffix('.git').endswith('The-OpenROAD-Project/'+name):
            raise ValueError(f'Unexpected upstream for {name}: {remote}')
        if git(directory,'status','--porcelain'):
            raise ValueError(f'{directory} is modified; keep the upstream checkout untouched')
        result[name]=dict(path=str(directory),remote=remote,commit=git(directory,'rev-parse','HEAD'))
    return result

def extract_7z(archive,destination):
    # libarchive is present on this host; no modifications/installations in PDK.
    lib=c.CDLL('libarchive.so.13')
    lib.archive_read_new.restype=c.c_void_p
    for fn in ('archive_read_support_filter_all','archive_read_support_format_all','archive_read_free'):
        getattr(lib,fn).argtypes=[c.c_void_p]
    lib.archive_read_open_filename.argtypes=[c.c_void_p,c.c_char_p,c.c_size_t]
    lib.archive_read_next_header.argtypes=[c.c_void_p,c.POINTER(c.c_void_p)]
    lib.archive_entry_pathname.argtypes=[c.c_void_p];lib.archive_entry_pathname.restype=c.c_char_p
    lib.archive_read_data.argtypes=[c.c_void_p,c.c_void_p,c.c_size_t];lib.archive_read_data.restype=c.c_ssize_t
    handle=lib.archive_read_new()
    try:
        lib.archive_read_support_filter_all(handle);lib.archive_read_support_format_all(handle)
        if lib.archive_read_open_filename(handle,str(archive).encode(),10240)!=0:
            raise ValueError(f'Cannot open {archive}')
        entry=c.c_void_p();outputs=[]
        while True:
            status=lib.archive_read_next_header(handle,c.byref(entry))
            if status==1:break
            if status!=0:raise ValueError(f'Archive header failure: {archive}')
            name=Path(lib.archive_entry_pathname(entry).decode()).name
            if not name.endswith('.lib'):raise ValueError(f'Unexpected archive entry: {name}')
            target=destination/name;buf=c.create_string_buffer(65536)
            with target.open('wb') as f:
                while True:
                    size=lib.archive_read_data(handle,buf,len(buf))
                    if size==0:break
                    if size<0:raise ValueError(f'Archive read failure: {archive}')
                    f.write(buf.raw[:size])
            outputs.append(target)
        return outputs
    finally:lib.archive_read_free(handle)

def verify_area_units(root,libraries):
    from estimate import liberty_cells,macro_catalog
    text=(root/'asap7sc7p5t_28/LEF/asap7sc7p5t_28_R_1x_220121a.lef').read_text()
    lef={n:float(w)*float(h) for n,w,h in re.findall(
        r'MACRO\s+(\S+).*?SIZE\s+([\d.]+)\s+BY\s+([\d.]+)',text,re.S)}
    count=0
    for path in libraries:
        for name,area in liberty_cells(path.read_text()).items():
            if name not in lef or abs(area-lef[name])>1e-7:
                raise ValueError(f'Standard-cell area/1x LEF mismatch: {name}')
            count+=1
    macros=macro_catalog(root/'asap7_sram_0p0/generated/LIB')
    for m in macros:
        text=(root/'asap7_sram_0p0/generated/LEF'/f"{m['name']}.lef").read_text()
        size=re.search(r'SIZE\s+([\d.]+)\s+BY\s+([\d.]+)',text)
        if not size or abs(float(size[1])*float(size[2])-m['area_um2'])>1e-5:
            raise ValueError(f"SRAM area/1x LEF mismatch: {m['name']}")
    return dict(stdcell_areas_checked=count,sram_areas_checked=len(macros),matches_1x_lef=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pdk-root',type=Path,default=DEFAULT_PDK)
    p.add_argument('--build-dir',type=Path,default=REPO/'build/fast64t4096e')
    p.add_argument('--out',type=Path)
    p.add_argument('--bsc-lib',type=Path,default=Path('/home/ubuntu/tools/bsc-2024.01-ubuntu-24.04/lib'))
    p.add_argument('--sv2v',default='/home/ubuntu/tools/sv2v/bin-sv2v')
    p.add_argument('--yosys',default='/home/ubuntu/yosys-062/yosys')
    p.add_argument('--prepare-only',action='store_true')
    p.add_argument('--sram-area-factor',type=float,default=1.0)
    a=p.parse_args();a.pdk_root=a.pdk_root.resolve()
    provenance=verify_pdk(a.pdk_root)
    out=(a.out or a.build_dir/'asic').resolve()
    if out==a.pdk_root or a.pdk_root in out.parents:
        raise ValueError('Output must be outside the upstream PDK directory')
    subprocess.run([sys.executable,str(HERE/'prepare.py'),'--build-dir',str(a.build_dir),
        '--out',str(out),'--bsc-lib',str(a.bsc_lib)],check=True)
    derived=out/'derived_libraries';derived.mkdir(exist_ok=True)
    libdir=a.pdk_root/'asap7sc7p5t_28/LIB/NLDM'
    libraries=[];archives=[]
    for group in ('INVBUF','SIMPLE','AO','OA','SEQ'):
        candidates=sorted(libdir.glob(f'asap7sc7p5t_{group}_RVT_TT_nldm_*.lib.7z'))
        if len(candidates)!=1:raise ValueError(f'Expected one {group} RVT TT archive, found {candidates}')
        archive=candidates[0]
        libraries.extend(extract_7z(archive,derived))
        archives.append(dict(path=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest()))
    units=verify_area_units(a.pdk_root,libraries)
    (out/'pdk_provenance.json').write_text(json.dumps(dict(repositories=provenance,
        archives=archives,corner='RVT TT',stdcell_area_units='um^2 (native 1x library areas)',
        area_verification=units),indent=2)+'\n')
    if not a.prepare_only:
        command=[sys.executable,str(HERE/'estimate.py'),str(out),'--sram-lib-dir',
            str(a.pdk_root/'asap7_sram_0p0/generated/LIB'),'--sv2v',a.sv2v,'--yosys',a.yosys,
            '--sram-area-factor',str(a.sram_area_factor)]
        for lib in libraries:command.extend(['--std-lib',str(lib)])
        subprocess.run(command,check=True)
    if verify_pdk(a.pdk_root)!=provenance:raise ValueError('Upstream checkout changed during this run')

if __name__=='__main__':main()

#!/usr/bin/env python3
"""Flatten a Verilator AST into one combinational netlist plus registers.

A module boundary is not a task boundary -- that was the whole problem -- so
the first step is to stop having module boundaries at all.  Every net gets a
hierarchical name, every instance port becomes an alias of the parent's net,
and what comes out is a single list of assignments over a flat name space.

Reads of a flop are emitted as `<reg>_q`, writes as `<reg>_d`, so the register
boundary is explicit in the names and the combinational part is acyclic.
"""
import sys, re, os, collections
import xml.etree.ElementTree as ET

_src = open(__file__.replace('flatten.py', 'vl2lotus2.py')).read().replace('\nmain()', '\n')
V = type(sys)('V'); exec(compile(_src, 'vl2lotus2.py', 'exec'), V.__dict__)
Unsupported = V.Unsupported

# Suffixes marking a flop's current/next value.  NOT '_q'/'_d': Rocket has real
# nets called `r_pte_d` (a PTE's dirty bit) next to a register called `r_pte`,
# and stripping two characters aliased them onto the same Lotus edge.
QS, DS = '_Qq', '_Dd'


class Flat:
    def __init__(self):
        self.width   = {}          # flat net -> bits
        self.assigns = collections.defaultdict(list)   # net -> [(idx,lsb,w,rhs)]
        self.deps    = collections.defaultdict(set)    # net -> {nets read}
        self.regs    = {}          # flat reg -> bits
        self.regseq  = collections.defaultdict(list)   # reg -> [(idx,lsb,w,rhs,guard)]
        self.regdeps = collections.defaultdict(set)
        self.mems    = {}          # flat mem -> (elem bits, count)
        self.top_in, self.top_out = [], []
        self.skipped = collections.Counter()
        self.pruned = 0


# Modules to drop entirely.  TileLink's TLMonitor is a protocol CHECKER:
# it tracks outstanding transactions in inflight_* registers purely to raise
# simulation assertions, has no output ports at all, and drives nothing in the
# design.  Carrying it means simulating verification logic on the accelerator.
PRUNE_RE = os.environ.get('PRUNE_MODULES', r'^TLMonitor')


def flatten(xml_path, top, prune=None):
    root = ET.parse(xml_path).getroot()
    T  = V.Types(root)
    em = V.Emitter(T)
    mods = {m.get('name'): V.Mod(m, T, em).build() for m in root.iter('module')}
    F = Flat()
    prune_rx = re.compile(prune or PRUNE_RE) if (prune or PRUNE_RE) else None

    def walk(name, prefix, portmap, depth=0):
        if name not in mods or depth > 60: return
        M = mods[name]
        loc = {}                                   # local name -> flat name
        def fn(n):
            if n in portmap: return portmap[n]
            if n not in loc: loc[n] = prefix + n
            return loc[n]

        regnames = {nm for nm, _ in M.regs}
        memnames = set(M.memw)
        def rd(x):                                  # a read
            f = fn(x)
            return f + QS if (x in regnames or x in memnames) else f
        def wr(x):                                  # an lvalue base
            f = fn(x)
            return f + DS if (x in regnames or x in memnames) else f

        # widths for everything this module declares
        for nm, w in M.ins + M.outs + M.locals:
            F.width.setdefault(fn(nm), w)
        for nm, w in M.regs:
            F.regs[fn(nm)] = w; F.width.setdefault(fn(nm), w)
        for nm, ew, cnt in M.mems:
            F.mems[fn(nm)] = (ew, cnt)

        em.rename, em.rename_lhs = rd, wr
        comb, seq, _rn = M.extract(rd)
        em.rename, em.rename_lhs = (lambda s: s), None

        for base, idx, lsb, w, rhs, _ln, deps in comb:
            if base.endswith(DS):                # a flop driven by a contassign
                F.regseq[base[:-len(DS)]].append((idx, lsb, w, rhs, None))
                F.regdeps[base[:-len(DS)]] |= deps
                for tok in re.findall(r'[A-Za-z_]\w*', (idx or '') + ' ' + (lsb or '')):
                    F.regdeps[base[:-len(DS)]].add(tok)
                continue
            F.assigns[base].append((idx, lsb, w, rhs))
            F.deps[base] |= deps
            # an index or bit position on the LEFT is read too
            for tok in re.findall(r'[A-Za-z_]\w*', (idx or '') + ' ' + (lsb or '')):
                F.deps[base].add(tok)
        for base, idx, lsb, w, rhs, guard in seq:
            r = base[:-len(DS)] if base.endswith(DS) else base
            F.regseq[r].append((idx, lsb, w, rhs, guard))
            for tok in re.findall(r'[A-Za-z_]\w*',
                                  ' '.join([rhs, guard or '', idx or '', lsb or ''])):
                F.regdeps[r].add(tok)

        for iname, dn, conns in M.insts:
            if dn not in mods: continue
            if prune_rx and prune_rx.match(dn):
                F.pruned += 1; continue
            sub, pm = mods[dn], {}
            for pn, dr, net, expr in conns:
                if net is not None:
                    pm[pn] = fn(net)
                elif expr is not None:             # expression connection
                    k = prefix + iname + '__' + pn
                    pw = dict(sub.ins + sub.outs).get(pn, 1)
                    F.width.setdefault(k, pw)
                    # NOTE(claude): `expr` was emitted by Mod.__init__ with the
                    # IDENTITY rename, so every net it names is a LOCAL name of
                    # this module, not a flat hierarchical one -- and no deps
                    # were recorded for it either.  For `.io_in(1'h1)` that is
                    # harmless (no names), but radiance has 6,608 ports wired to
                    # real expressions (`.io_deq_ready(~DoConfig)`), and each one
                    # emitted a bare `DoConfig` that no task ever declares: 12,747
                    # of radiance's 12,751 undeclared identifiers came from here.
                    # (It is also silently WRONG when the local name happens to
                    # match some other module's flat name.)  Re-emit the node
                    # with this instance path's own rename, and record the deps
                    # so prune_dead/copy_propagate see the reads.
                    node = M.inst_port_x.get((iname, pn))
                    if node is not None:
                        em.rename, em.rename_lhs = rd, wr
                        try: expr = em.e(node)
                        except Unsupported: pass
                        em.rename, em.rename_lhs = (lambda s: s), None
                        F.deps[k] |= {rd(v.get('name').replace('.', '__').replace('$', '_'))
                                      for v in node.iter('varref')}
                    F.assigns[k].append((None, None, pw, expr))
                    pm[pn] = k
            walk(dn, prefix + iname + '__', pm, depth + 1)

    Mt = mods[top]
    F.top_in  = [(n, w) for n, w in Mt.ins]
    F.top_out = [(n, w) for n, w in Mt.outs]
    walk(top, '', {})

    # deps referencing things that are not nets (C++ helpers, types) are dropped
    for n in F.width:
        assert not (n.endswith(QS) or n.endswith(DS)), f"net name collides with the flop suffix: {n}"
    known = set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems}
    for d in (F.deps, F.regdeps):
        for k in list(d):
            d[k] = {x for x in d[k] if x in known}
    for k in list(F.deps):
        F.deps[k].discard(k)                       # read-modify-write self-read
    return F


if __name__ == '__main__':
    F = flatten(sys.argv[1], sys.argv[2])
    print(f"nets      : {len(F.width):,}")
    print(f"comb nets : {len(F.assigns):,}")
    print(f"registers : {len(F.regs):,}")
    print(f"memories  : {len(F.mems):,}")
    print(f"assigns   : {sum(len(v) for v in F.assigns.values()):,}")
    print(f"reg stmts : {sum(len(v) for v in F.regseq.values()):,}")
    print(f"top ports : {len(F.top_in)} in, {len(F.top_out)} out")

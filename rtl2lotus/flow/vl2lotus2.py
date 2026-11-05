#!/usr/bin/env python3
"""Verilator XML AST  ->  Lotus task-dataflow DSL.

    verilator --xml-only --top-module <top> design.v
    vl2lotus2.py <Vtop.xml> <top> <out_prefix>

Emits two files, mirroring how Lotus's own benchmarks are split:

  <prefix>.h    one TASK per Verilog module: its combinational cone plus the
                next-state function of every flop it owns.
  gen<Prefix>.cpp  the generator: Reg<> per flop, Wire<> per net that crosses a
                module boundary, and one task() call per module instance.

The mapping is structural, not heuristic: FIRRTL-emitted Verilog connects every
instance port through a dedicated wire and expresses all combinational logic as
continuous assignments, so a module boundary IS a task boundary.  Registers are
the `always @(posedge clk)` blocks; their reset mux stays in the task body as a
ternary, exactly as a hand-written Lotus task would write it.

Not handled, and counted in the report rather than silently dropped:
  * signals wider than 64 bits (need a multi-word Word type)
  * unpacked arrays -> memories (Lotus wants these as PARTIAL Reg<array>)
  * $display/$stop/$readmem (simulation-only; dropped on purpose)
"""
import sys, re, os, collections
# NOTE(claude): radiance-gemmini nests expressions far deeper than the BOOM
# designs; the default 1000-frame limit overflows while building them.
sys.setrecursionlimit(200000)
import xml.etree.ElementTree as ET

# ----------------------------------------------------------------- dtypes
class Types:
    def __init__(self, root):
        self.bits = {}      # dtype_id -> bit width (packed)
        self.arr  = {}      # dtype_id -> (elem_dtype_id, n_elems) for unpacked
        self.sub  = {}
        raw = {}
        for tt in root.iter('typetable'):
            for e in tt:
                raw[e.get('id')] = e
        self.raw = raw
        for i in raw: self._bits(i)

    def _range(self, e):
        l, r = e.get('left'), e.get('right')
        if l is not None:
            return abs(int(l) - int(r)) + 1
        rg = e.find('range')                    # packed/unpacked array bounds
        if rg is not None:
            k = [c for c in rg if c.tag == 'const']
            if len(k) == 2:
                def val(c):
                    t = c.get('name', '0')
                    m = re.match(r"(\d+)'(s?)([hbdo]?)([0-9a-fA-F_]+)$", t)
                    if not m: return 0
                    return int(m.group(4).replace('_', ''),
                               {'h': 16, 'b': 2, 'o': 8, 'd': 10, '': 10}[m.group(3)])
                return abs(val(k[0]) - val(k[1])) + 1
        return None

    def _bits(self, i, depth=0):
        if i in self.bits: return self.bits[i]
        e = self.raw.get(i)
        if e is None or depth > 8:
            self.bits[i] = 1; return 1
        if e.tag == 'basicdtype':
            w = self._range(e) or 1
        elif e.tag == 'packarraydtype':
            n = self._range(e) or 1
            w = n * self._bits(e.get('sub_dtype_id'), depth+1)
        elif e.tag == 'unpackarraydtype':
            n = self._range(e) or 1
            sub = e.get('sub_dtype_id')
            self.arr[i] = (sub, n)
            w = self._bits(sub, depth+1)
        elif e.tag in ('refdtype', 'constdtype', 'memberdtype', 'enumdtype'):
            w = self._bits(e.get('sub_dtype_id'), depth+1)
        elif e.tag == 'structdtype':
            w = sum(self._bits(c.get('sub_dtype_id'), depth+1) for c in e) or 1
        else:
            w = self._range(e) or 1
        self.bits[i] = w
        return w

    def width(self, n):
        d = n.get('dtype_id')
        return self.bits.get(d, 32) if d else 32
    def is_mem(self, dtype_id):
        return dtype_id in self.arr

def nwords(w):
    return (w + 31) // 32

def ctype(w):
    if w <= 8:  return 'uint8_t'
    if w <= 16: return 'uint16_t'
    if w <= 32: return 'uint32_t'
    # NOT uint64_t: that is `unsigned long` on the x86-64 host but `unsigned
    # long long` on the RV32 cores, and Lotus sizes the type by the NAME the
    # host generator prints -- so it would size a 64-bit edge as 4 bytes.
    if w <= 64: return 'unsigned long long'
    return f'W<{nwords(w)}>'          # multi-word, see wide.h

def is_wide(w):
    return w > 64

def native(w):
    if w > 64: return 32 * nwords(w)
    return 8 if w <= 8 else 16 if w <= 16 else 32 if w <= 32 else 64

# ----------------------------------------------------------------- expressions
BIN = {'add':'+','sub':'-','mul':'*','muls':'*','and':'&','or':'|','xor':'^',
       'eq':'==','neq':'!=','lt':'<','lte':'<=','gt':'>','gte':'>=',
       'lts':'<','ltes':'<=','gts':'>','gtes':'>=',
       'shiftl':'<<','shiftr':'>>','shiftrs':'>>',
       'logand':'&&','logor':'||','divs':'/','div':'/','moddiv':'%','modvis':'%'}
UN  = {'not':'~','lognot':'!','negate':'-'}
SIGNED = {'muls','lts','ltes','gts','gtes','shiftrs','divs'}
NEEDS_MASK = {'add','sub','mul','muls','shiftl','not','negate','concat','replicate','extends'}

class Unsupported(Exception): pass

# PROBE=1 promotes every internal net to a task output, so an equivalence
# harness can diff them against Verilator one signal at a time.
PROBE = bool(os.environ.get('PROBE'))

class Emitter:
    def __init__(self, T):
        self.T = T
        self.stats = collections.Counter()
        # hook: lets the flattener re-emit the same expressions with
        # hierarchical names, instead of re-implementing the emitter
        self.rename = lambda s: s
        self.rename_lhs = None   # lvalue bases: written, so they take _d not _q

    def const_at(self, n, bits):
        """the same constant, narrowed to `bits` -- Verilator keeps a var's
        constant driver at the CONSTANT's width, which for a string parameter
        can be far wider than the net it drives"""
        v = self.const_value(n)
        if v is None: return self.const(n)
        v &= (1 << bits) - 1
        if bits > 64:
            N = nwords(bits)
            return f"W<{N}>{{" + ', '.join(f"0x{(v >> (32*i)) & 0xffffffff:x}u"
                                           for i in range(N)) + "}"
        return f"0x{v:x}{'ull' if bits > 32 else 'u'}"

    def const_value(self, n):
        m = re.match(r"(\d+)'(s?)([hbdo]?)([0-9a-fA-FxXzZ_?]+)$", n.get('name', ''))
        if not m: return None
        d = re.sub(r'[xXzZ?]', '0', m.group(4).replace('_', ''))
        return int(d, {'h': 16, 'b': 2, 'o': 8, 'd': 10, '': 10}[m.group(3)])

    def const(self, n):
        t = n.get('name', "0")
        m = re.match(r"(\d+)'(s?)([hbdo]?)([0-9a-fA-FxXzZ_?]+)$", t)
        if not m: raise Unsupported('const ' + t)
        w, base, digits = int(m.group(1)), m.group(3), m.group(4).replace('_', '')
        digits = re.sub(r'[xXzZ?]', '0', digits)
        v = int(digits, {'h': 16, 'b': 2, 'o': 8, 'd': 10, '': 10}[base])
        if w > 64:
            N = nwords(w)
            words = ', '.join(f"0x{(v >> (32 * i)) & 0xffffffff:x}u" for i in range(N))
            return f"W<{N}>{{{words}}}"
        suf = 'ull' if w > 32 else 'u'
        return f"0x{v:x}{suf}"

    def mask(self, s, w):
        nw = native(w)
        if is_wide(w):
            return s if w == nw else f"wtrim<{nwords(w)}>({s}, {w})"
        if w >= nw: return s
        m = (1 << w) - 1
        suf = 'ull' if nw > 32 else 'u'
        return f"({s} & 0x{m:x}{suf})"

    def cast(self, n):
        """signed reinterpretation for the *s ops"""
        w = self.T.width(n)
        c = ctype(w)
        if is_wide(w): raise Unsupported('signed op on wide operand')
        sc = {'uint8_t': 'int8_t', 'uint16_t': 'int16_t',
              'uint32_t': 'int32_t', 'unsigned long long': 'long long'}[c]
        # A Verilog signed value narrower than its C holder must be
        # sign-extended, not just reinterpreted: 4'sh f is -1, (int8_t)0xf is 15.
        return f"vsext<{sc}>({self.e(n)}, {w})"

    def wide(self, n, t, k, w):
        """expression whose RESULT is wider than 64 bits"""
        N = nwords(w)
        if t == 'varref': return self.rename(n.get('name').replace('.', '__').replace('$', '_'))
        if t == 'const':  return self.const(n)
        if t == 'cond':
            return f"({self.e(k[0])} ? {self.toW(k[1], N)} : {self.toW(k[2], N)})"
        if t in ('and', 'or', 'xor'):
            return f"w{t}({self.toW(k[0], N)}, {self.toW(k[1], N)})"
        if t == 'not':
            return f"wnot({self.toW(k[0], N)}, {w})"
        if t == 'add':
            return f"wadd({self.toW(k[0], N)}, {self.toW(k[1], N)}, {w})"
        if t == 'sub':
            return f"wsub({self.toW(k[0], N)}, {self.toW(k[1], N)}, {w})"
        if t in ('mul', 'muls'):
            return f"wmul({self.toW(k[0], N)}, {self.toW(k[1], N)}, {w})"
        if t == 'shiftl':
            return f"wshl({self.toW(k[0], N)}, {self.shamt(k[1])}, {w})"
        if t == 'shiftr':
            return self.mask(f"wshr({self.toW(k[0], N)}, {self.shamt(k[1])})", w)
        if t == 'shiftrs':
            ow = self.T.width(k[0])
            return self.mask(f"wshrs({self.toW(k[0], N)}, {self.shamt(k[1])}, {ow})", w)
        if t == 'extend':
            return self.toW(k[0], N)
        if t == 'extends':
            # a SIGN-extend: zero-extending here silently turns every negative
            # operand of a $signed multiply into a huge positive one.
            cw = self.T.width(k[0])
            if is_wide(cw):
                return f"wsextend<{N}>({self.e(k[0])}, {cw}, {w})"
            return f"wfroms<{N}>({self.e(k[0])}, {cw}, {w})"
        if t == 'concat':
            lo_w = self.T.width(k[1])
            return self.mask(f"wor(wshl({self.toW(k[0], N)}, {lo_w}, {w}), "
                             f"{self.toW(k[1], N)})", w)
        if t == 'replicate':
            cnt = int(self.const(k[1]).rstrip('ul'), 0) if k[1].tag == 'const' else None
            if cnt is None: raise Unsupported('dynamic wide replicate')
            uw = self.T.width(k[0])
            acc = self.toW(k[0], N)
            for i in range(1, cnt):
                acc = f"wor({acc}, wshl({self.toW(k[0], N)}, {i * uw}, {w}))"
            return self.mask(acc, w)
        if t == 'sel':
            base, lsb = k[0], k[1]
            bw = self.T.width(base)
            src = self.toW(base, nwords(bw)) if is_wide(bw) else f"wfromu<{N}>({self.e(base)})"
            return self.mask(f"wresize<{N}>(wshr({src}, {self.shamt(lsb)}))", w)
        if t == 'arraysel':
            return f"{self.e(k[0])}[{self.e(k[1])}]"
        raise Unsupported('wide ' + t)

    def lval(self, n):
        """Decompose an assignment target into (base, index, lsb, width).

        yosys's write_verilog emits memory writes one bit at a time
        (`ram[addr][7:7] <= d[7]`), so a part-select can appear on the LEFT of
        an assignment; that is a read-modify-write, not an rvalue shift.
        """
        t = n.tag
        if t == 'varref':
            raw = n.get('name').replace('.', '__').replace('$', '_')
            f = self.rename_lhs or self.rename
            return (f(raw), None, None, self.T.width(n))
        k = [c for c in n if c.tag != 'range']
        if t == 'arraysel':
            base, idx, lsb, w = self.lval(k[0])
            if idx is not None: raise Unsupported('nested arraysel lvalue')
            return (base, self.e(k[1]), None, self.T.width(n))
        if t == 'sel':
            base, idx, lsb, w = self.lval(k[0])
            if lsb is not None: raise Unsupported('nested part-select lvalue')
            return (base, idx, self.e(k[1]), self.T.width(n))
        raise Unsupported('lvalue ' + t)

    def toW(self, n, N):
        """operand as an N-word value"""
        w = self.T.width(n)
        if is_wide(w):
            return self.e(n) if nwords(w) == N else f"wresize<{N}>({self.e(n)})"
        return f"wfromu<{N}>({self.e(n)})"

    def w(self, n, rc):
        """operand, widened to the result's C type -- C++ would otherwise
        promote a uint32_t shift/concat operand to int and drop the top bits."""
        c = ctype(self.T.width(n))
        return f"(({rc}){self.e(n)})" if c != rc else self.e(n)

    def shamt(self, n):
        """NOTE(claude): a dynamic shift amount or bit index, as an `unsigned`.

        The amount can itself be a signal WIDER than 64 bits -- radiance's
        gemmini shifts by 95- and 4351-bit operands -- and then `self.e(n)` is
        a `W<N>`, which none of wshl/wshr/wshrs/wsel64/vshl/vshr accepts.
        `wamt()` narrows it with saturation, which is exact: a Verilog shift is
        already 0 (or the sign fill) long before the amount reaches 2^31.
        Narrow amounts are emitted exactly as before.
        """
        e = self.e(n)
        return f"wamt({e})" if is_wide(self.T.width(n)) else e

    def e(self, n):
        t = n.tag
        w = self.T.width(n)
        if t == 'varref':
            return self.rename(n.get('name').replace('.', '__').replace('$', '_'))
        if t == 'const':
            return self.const(n)
        k = [c for c in n if c.tag not in ('range',)]
        if is_wide(w):
            return self.wide(n, t, k, w)
        if t == 'eq' and is_wide(self.T.width(k[0])):
            N = nwords(self.T.width(k[0]))
            return f"weq({self.toW(k[0], N)}, {self.toW(k[1], N)})"
        if t == 'neq' and is_wide(self.T.width(k[0])):
            N = nwords(self.T.width(k[0]))
            return f"(!weq({self.toW(k[0], N)}, {self.toW(k[1], N)}))"
        if t == 'redor' and is_wide(self.T.width(k[0])):
            return f"wredor({self.e(k[0])})"
        if t == 'redand' and is_wide(self.T.width(k[0])):
            return f"wredand({self.e(k[0])}, {self.T.width(k[0])})"
        if t == 'sel' and is_wide(self.T.width(k[0])):
            return f"wsel64({self.e(k[0])}, {self.shamt(k[1])}, {self.T.width(n)})"
        if t in BIN and any(is_wide(self.T.width(x)) for x in k[:2]):
            bw = max(self.T.width(k[0]), self.T.width(k[1]))
            N, a, b = nwords(bw), self.toW(k[0], nwords(bw)), self.toW(k[1], nwords(bw))
            if t in ('lt', 'lts'):   return (f"wlt({a}, {b})" if t == 'lt'
                                             else f"wlts({a}, {b}, {bw})")
            if t in ('gt', 'gts'):   return (f"wlt({b}, {a})" if t == 'gt'
                                             else f"wlts({b}, {a}, {bw})")
            if t in ('lte', 'ltes'): return (f"(!wlt({b}, {a}))" if t == 'lte'
                                             else f"(!wlts({b}, {a}, {bw}))")
            if t in ('gte', 'gtes'): return (f"(!wlt({a}, {b}))" if t == 'gte'
                                             else f"(!wlts({a}, {b}, {bw}))")
            raise Unsupported(f'wide operand to {t}')
        if t in BIN:
            rc = ctype(w)
            if t == 'shiftrs':
                c = ctype(self.T.width(k[0]))
                sc = {'uint8_t': 'int8_t', 'uint16_t': 'int16_t',
                      'uint32_t': 'int32_t', 'unsigned long long': 'long long'}[c]
                s = f"vshrs<{sc}>({self.e(k[0])}, {self.shamt(k[1])}, {self.T.width(k[0])})"
            elif t in SIGNED:
                # both operands, not just the left one: Verilator canonicalises
                # `$signed(x) >= 4'sh3` into `3 <= x`, and an unsigned right
                # operand there silently makes every negative x compare high.
                s = f"({self.cast(k[0])} {BIN[t]} {self.cast(k[1])})"
            elif t in ('eq','neq','lt','lte','gt','gte','logand','logor'):
                s = f"({self.e(k[0])} {BIN[t]} {self.e(k[1])})"
            elif t in ('shiftl', 'shiftr'):
                fn = 'vshl' if t == 'shiftl' else 'vshr'
                s = f"{fn}({self.w(k[0], rc)}, {self.shamt(k[1])})"
            elif t in ('and', 'or', 'xor'):
                # NOTE: do NOT cast unconditionally here -- it nests a cast per
                # level and the expression splitter can no longer see the
                # top-level operator.  -Wbitwise-instead-of-logical is disabled
                # for generated code instead.
                s = f"({self.w(k[0], rc)} {BIN[t]} {self.w(k[1], rc)})"
            else:
                s = f"({self.w(k[0], rc)} {BIN[t]} {self.w(k[1], rc)})"
            return self.mask(s, w) if t in NEEDS_MASK else s
        if t in UN:
            if is_wide(self.T.width(k[0])): raise Unsupported(f'wide operand to {t}')
            c = ctype(w)
            # always cast: `~(a != 0)` is a bitwise negation of a bool, which
            # clang rejects under -Werror
            s = f"({UN[t]}({c})({self.e(k[0])}))"
            return self.mask(s, w) if t in NEEDS_MASK else s
        if t == 'cond':
            return f"({self.e(k[0])} ? {self.e(k[1])} : {self.e(k[2])})"
        if t == 'sel':
            base, lsb, wid = k[0], k[1], k[2]
            bw = self.T.width(base)
            sw = int(re.sub(r".*'[hbdo]", '', wid.get('name','1')), 16) if "'h" in (wid.get('name') or '') else None
            sw = self.T.width(n)
            sh = self.shamt(lsb)
            s = self.e(base) if sh in ('0x0u', '0x0ull') else f"vshr({self.e(base)}, {sh})"
            # The slice keeps the BASE's C type, so mask against that width, not
            # against the slice's own native width -- io_lhs[31:0] out of a
            # uint64_t needs & 0xffffffff even though 32 == native(32).
            if sw < native(bw):
                m = (1 << sw) - 1
                s = f"({s} & 0x{m:x}{'ull' if native(bw) > 32 else 'u'})"
            return s
        if t in ('extend',):
            # a zero-extend is a WIDENING: emit the cast, or a 24x24 multiply
            # extended to 48 bits still gets computed in uint32_t and truncated.
            return self.w(k[0], ctype(w))
        if t == 'extends':
            inner, iw = self.e(k[0]), self.T.width(k[0])
            c = ctype(w); sh = native(w) - iw
            if sh <= 0: return inner
            sc = {'uint8_t':'int8_t','uint16_t':'int16_t','uint32_t':'int32_t','unsigned long long':'long long'}[c]
            return self.mask(f"(({c})((({sc})(({c}){inner} << {sh})) >> {sh}))", w)
        if t == 'concat':
            lo_w = self.T.width(k[1]); rc = ctype(w)
            return self.mask(f"(({self.w(k[0], rc)} << {lo_w}) | {self.w(k[1], rc)})", w)
        if t == 'replicate':
            cnt = int(self.const(k[1]).rstrip('ul'), 0) if k[1].tag == 'const' else None
            uw = self.T.width(k[0])
            if cnt is None: raise Unsupported('dynamic replicate')
            rc = ctype(w)
            parts = " | ".join(f"({self.w(k[0], rc)} << {i*uw})" for i in range(cnt)) or '0u'
            return self.mask(f"({parts})", w)
        if t in ('redor',):   return f"(({self.e(k[0])}) != 0)"
        if t in ('redand',):
            iw = self.T.width(k[0]); m = (1 << iw) - 1
            return f"(({self.e(k[0])}) == 0x{m:x}u)"
        if t == 'redxor':
            return f"(__builtin_parityll({self.e(k[0])}))"
        if t == 'arraysel':
            return f"{self.e(k[0])}[{self.e(k[1])}]"
        if t in ('initarray','func','funcref','cmethodhard'):
            raise Unsupported(t)
        raise Unsupported(t)

# ----------------------------------------------------------------- module walk
class Mod:
    def __init__(self, xml, T, em):
        self.xml, self.T, self.em = xml, T, em
        self.name = xml.get('name')
        self.ins, self.outs, self.locals = [], [], []
        self.mems = []
        self.varw, self.memw = {}, {}
        for v in xml.findall('var'):
            nm = v.get('name'); d = v.get('dir'); dt = v.get('dtype_id')
            w  = T.bits.get(dt, 1)
            if T.is_mem(dt):
                sub, n = T.arr[dt]
                self.mems.append((nm, T.bits.get(sub, 1), n))
                self.memw[nm] = (T.bits.get(sub, 1), n)
                continue
            self.varw[nm] = w
            rec = (nm, w)
            if d == 'input': self.ins.append(rec)
            elif d == 'output': self.outs.append(rec)
            elif d is None: self.locals.append(rec)
        self.insts = []
        # NOTE(claude): the XML node behind every EXPRESSION port connection,
        # keyed (instance, port).  `expr` below is emitted here, at build()
        # time, when em.rename is the IDENTITY -- so it carries this module's
        # LOCAL net names.  That is fine for `.io_in(1'h1)` (no names at all)
        # but wrong for `.io_deq_ready(~DoConfig)`: the flattener must re-emit
        # the expression with its own hierarchical rename, and it needs the
        # node to do that.
        self.inst_port_x = {}
        for c in xml.findall('instance'):
            conns = []
            for p in c.findall('port'):
                k = list(p)
                net = k[0].get('name') if k and k[0].tag == 'varref' else None
                expr = None
                if net is None and k:
                    # Verilator constant-folds port connections (.io_in(1'h1)),
                    # so a port need not be a plain net -- keep the expression.
                    try: expr = em.e(k[0])
                    except Unsupported: expr = None
                    if expr is not None:
                        self.inst_port_x[(c.get('name'), p.get('name'))] = k[0]
                conns.append((p.get('name'), p.get('direction'), net, expr))
            self.insts.append((c.get('name'), c.get('defName'), conns))
        # nets driven by a child instance output = this task's INPUTS
        self.child_out = set(); self.child_in = set()
        for _, _, conns in self.insts:
            for pn, d, net, _x in conns:
                if net is None: continue
                (self.child_out if d == 'out' else self.child_in).add(net)
        self.alias_to, self.regport = {}, {}
        self.regs = []      # (name, width)
        self.seq  = []      # statement list from posedge alwayses
        self.comb = []      # (lhs_expr, rhs_expr) from contassign
        self.skipped = collections.Counter()

    def build(self):
        self.comb, self.seq, regnames = self.extract(lambda s: s)
        return self._finish(regnames)

    def extract(self, rename):
        """Re-emit this module's assignments with `rename` applied to every
        net name.  build() uses identity; the flattener passes a hierarchical
        mapping so one module body can be inlined at many instance paths."""
        em = self.em
        prev, em.rename = em.rename, rename
        self.comb, self.seq = [], []
        # Verilator folds `assign x = <constant>;` into a <const> child of the
        # <var> rather than leaving a contassign, so those drivers live here.
        for var in self.xml.findall('var'):
            kids = [c for c in var if c.tag == 'const']
            if not kids: continue
            nm = var.get('name')
            if nm in self.memw: continue
            try:
                w = self.varw.get(nm, 1)
                flat = rename(nm)          # must be hierarchical when flattening
                self.comb.append((flat, None, None, w,
                                  em.const_at(kids[0], w), flat, set()))
            except Unsupported as u:
                self.skipped[f'varconst:{u}'] += 1
        for ca in self.xml.findall('contassign'):
            k = list(ca)
            try:
                lhs_s, rhs_s = em.e(k[-1]), em.e(k[0])
            except Unsupported as u:
                self.skipped[f'contassign:{u}'] += 1
                continue
            try:
                base, idx, lsb, w = em.lval(k[-1])
            except Unsupported as u:
                self.skipped[f'contassign-lhs:{u}'] += 1
                continue
            deps = {rename(v.get('name').replace('.', '__').replace('$', '_'))
                    for v in k[0].iter('varref')}
            self.comb.append((base, idx, lsb, w, rhs_s, base, deps))
        regnames = set()
        for a in self.xml.findall('always'):
            st = a.find('sentree')
            if st is None or not any(si.get('edgeType') in ('POS','NEG') for si in st):
                self.skipped['always:comb'] += 1; continue
            body = []
            try:
                self._stmts(list(a), body, regnames)
            except Unsupported as u:
                self.skipped[f'always:{u}'] += 1; continue
            self.seq.extend(body)
        comb, seq = self.comb, self.seq
        em.rename = prev
        return comb, seq, regnames

    def _finish(self, regnames):
        # An output that is just `assign O = <some flop>` does not need a
        # same-cycle Wire: the port IS that register's edge.  Typing it as a
        # Reg (cycleDelta 1) is what breaks parent<->child task cycles.
        alias = {}
        for base, idx, lsb, w, rhs, ln, _deps in self.comb:
            if idx is None and lsb is None and re.fullmatch(r'[A-Za-z_]\w*', rhs):
                alias[base] = rhs
        def chase(n, d=0):
            seen = set()
            while n in alias and n not in seen and d < 64:
                seen.add(n); n = alias[n]; d += 1
            return n
        self.alias_to = {o: chase(o) for o, _ in self.outs}
        self.regport, taken = {}, set()
        for o, _w in self.outs:
            src = self.alias_to[o]
            if src in regnames and src not in self.memw and src not in taken:
                self.regport[o] = src; taken.add(src)
        self.memregs = sorted(r for r in regnames if r in self.memw)
        for r in sorted(regnames):
            if r in self.memw: continue
            self.regs.append((r, self.varw.get(r, 1)))
        return self

    def _stmts(self, nodes, out, regnames, guard=None):
        em = self.em
        for n in nodes:
            t = n.tag
            if t in ('sentree','display','sformatf','stop','finish','time',
                     'scopename','comment','text','readmem','initial','initialstatic'):
                continue
            if t == 'begin':
                self._stmts(list(n), out, regnames, guard); continue
            if t == 'if':
                k = list(n)
                cond = em.e(k[0])
                self._stmts(list(k[1]) if len(k) > 1 else [], out, regnames,
                            cond if guard is None else f"({guard} && {cond})")
                if len(k) > 2:
                    self._stmts(list(k[2]), out, regnames,
                                f"(!{cond})" if guard is None else f"({guard} && !{cond})")
                continue
            if t in ('assigndly', 'assign'):
                k = list(n); lhs, rhs = k[-1], k[0]
                base, idx, lsb, w = em.lval(lhs)
                regnames.add(base)
                out.append((base, idx, lsb, w, em.e(rhs), guard))
                continue
            raise Unsupported(t)

# ----------------------------------------------------------------- emit
def rmw(tgt, rhs, lsb, w, holder_bits):
    """tgt[lsb +: w] = rhs, as an assignment to the whole holder"""
    if is_wide(holder_bits):
        N, H = nwords(holder_bits), holder_bits
        m = f"wnot(W<{N}>{{}}, {w})"                     # ones in [0, w)
        # the slice being written may itself be narrow, and a narrow value has
        # to be built into an N-word one rather than resized from one
        v = f"wresize<{N}>({rhs})" if is_wide(w) else f"wfromu<{N}>({rhs})"
        return (f"{tgt} = wor(wand({tgt}, wnot(wshl({m}, {lsb}, {H}), {H})), "
                f"wshl({v}, {lsb}, {H}));")
    c, mask = ctype(holder_bits), (1 << w) - 1
    suf = 'ull' if native(holder_bits) > 32 else 'u'
    return (f"{tgt} = ({c})(({tgt} & ~(({c})0x{mask:x}{suf} << {lsb})) "
            f"| ((({c}){rhs} & 0x{mask:x}{suf}) << {lsb}));")

def emit(root, top, prefix):
    T  = Types(root)
    em = Emitter(T)
    mods = {}
    for m in root.iter('module'):
        mods[m.get('name')] = Mod(m, T, em).build()

    # reachable set
    reach, order = set(), []
    def walk(n, d=0):
        if n in reach or n not in mods or d > 60: return
        reach.add(n)
        for _, dn, _ in mods[n].insts: walk(dn, d+1)
        order.append(n)
    walk(top)

    # Fixpoint: a port is Reg-typed if it is backed by a flop anywhere below it.
    regout = {n: set(mods[n].regport) for n in mods}
    regnet = {n: set() for n in mods}
    changed = True
    while changed:
        changed = False
        for n in order:
            M = mods[n]
            outs_n = {o for o, _ in M.outs}
            for _iname, dn, conns in M.insts:
                if dn not in mods: continue
                for pn, dr, net, _e in conns:
                    if dr != 'out' or net is None or pn not in regout[dn]: continue
                    if net not in regnet[n]:
                        regnet[n].add(net); changed = True
                    if net in outs_n and net not in regout[n]:
                        regout[n].add(net); changed = True
                    for o in outs_n:
                        if M.alias_to.get(o) == net and o not in regout[n]:
                            regout[n].add(o); changed = True

    H, G, emitted = [], [], {}
    H.append('// Generated by vl2lotus2.py -- do not edit.\n#include <cstdint>\n#include <array>\n#include "wide.h"\n#include "lotus_task_api.h"\n')
    stats = collections.Counter()
    for name in order:
        M = mods[name]
        args, seen, memout = [], set(), []
        def add(kind, w, nm):
            if (kind, nm) in seen: return
            seen.add((kind, nm))
            c = ctype(w)
            if is_wide(w): stats['arg:wide'] += 1
            args.append(f"ARG({kind:<3}, FULL, {c:<8}) {nm}")
        regset = {r for r, _ in M.regs}
        memset = set(M.memw)
        for nm, (ew, n) in sorted(M.memw.items()):
            c = ctype(ew)
            tname = f"{name}_{nm}_t"
            H.append(f"using {tname} = std::array<{c}, {n}>;")
            seen.add(('IN', nm + '_q')); args.append(f"ARG(IN , PARTIAL, {tname}) {nm}_q")
            if nm in M.memregs:
                seen.add(('OUT', nm + '_d')); memout.append(f"ARG(OUT, PARTIAL, {tname}) {nm}_d")
        for nm, w in M.ins:
            if nm in regset: continue
            add('IN', w, nm)
        for nm in sorted(M.child_out):
            w = dict(M.locals + M.outs).get(nm, 1)
            if nm in regset: continue
            add('IN', w, nm)
        for nm, w in M.regs: add('IN', w, nm + '_q')
        for nm, w in M.outs:
            if nm in M.regport: continue        # carried by the register's edge
            add('OUT', w, nm)
        for nm in sorted(M.child_in):
            w = dict(M.locals + M.outs).get(nm, 1); add('OUT', w, nm)
        for nm, w in M.regs: add('OUT', w, nm + '_d')
        if PROBE:
            used = {a.split(') ')[-1] for a in args}
            for nm, w in M.locals:
                if nm in regset or nm in memset or nm in used: continue
                add('OUT', w, nm)
        args += memout
        if not args: continue
        emitted[name] = True
        H.append(f"TASK {name}_task(")
        H.append(',\n'.join('    ' + a for a in args) + ') {')
        declared = {a.split(') ')[-1] for a in args}
        for nm, w in M.outs:                 # Reg-backed: now a task-local
            if nm in M.regport and nm not in declared:
                c = ctype(w)
                H.append(f"    {c} {nm}{' {}' if is_wide(w) else ' = 0'};")
        for nm, w in M.locals:
            if nm in declared or nm in regset or nm in memset: continue
            c = ctype(w)
            H.append(f"    {c} {nm}{' {}' if is_wide(w) else ' = 0'};")
        probe_extra = [nm for nm, w in M.locals
                       if PROBE and nm not in regset and nm not in memset
                       and nm not in {a.split(') ')[-1] for a in args[:0]}]
        # Continuous assigns are declaration-ordered in the Verilog, which is not
        # necessarily dataflow order -- a task body is straight-line C++, so sort.
        defs = {}
        for i, (_, _, _, _, _, ln, _) in enumerate(M.comb):
            if ln is not None: defs.setdefault(ln, []).append(i)
        seen_i, order_i, stack = set(), [], []
        def visit(i, depth=0):
            if i in seen_i: return
            seen_i.add(i)
            if depth > 400: order_i.append(i); return
            for d in M.comb[i][6]:
                for j in defs.get(d, ()):
                    if j != i: visit(j, depth + 1)
            order_i.append(i)
        for i in range(len(M.comb)):
            visit(i)
        qnames = regset | memset
        qsub = (lambda t: re.sub(r'\b(' + '|'.join(re.escape(r) for r in qnames) + r')\b',
                                 r'\1_q', t)) if qnames else (lambda t: t)
        # a target written through several part-selects must start at zero:
        # the untouched fields would otherwise keep last cycle's value
        wmapall = dict(M.locals + M.outs + M.ins)
        for nm in sorted({c[5] for c in M.comb if c[2] is not None}):
            if nm not in regset and nm not in memset:
                ww = wmapall.get(nm, 32)
                H.append(f"    {nm} = {ctype(ww)}{{}};" if is_wide(ww)
                         else f"    {nm} = 0;")
        for i in order_i:
            base, idx, lsb, w, rhs, ln, _ = M.comb[i]
            if ln in regset or ln in memset:
                stats['skip:contassign-to-reg'] += 1
                continue
            tgt = base + (f"[{qsub(idx)}]" if idx is not None else '')
            rhs2 = qsub(rhs)
            if lsb is None:
                H.append(f"    {tgt} = {rhs2};")
            else:
                ew = wmapall.get(base, M.varw.get(base, 32))
                H.append("    " + rmw(tgt, rhs2, qsub(lsb), w, ew))
        for nm, w in M.regs:
            H.append(f"    {nm}_d = {nm}_q;")
        for base, idx, lsb, w, rhs, guard in M.seq:
            d = base + '_d' if base in (regset | memset) else base
            if idx is not None: d += f"[{qsub(idx)}]"
            rhs2 = qsub(rhs)
            if lsb is None:
                stmt = f"{d} = {rhs2};"
            else:
                ew = (M.memw[base][0] if base in memset
                      else dict(M.locals + M.outs + M.ins).get(base, M.varw.get(base, 32)))
                stmt = rmw(d, rhs2, qsub(lsb), w, ew)
            if guard: H.append(f"    if ({qsub(guard)}) {stmt}")
            else:     H.append(f"    {stmt}")
        H.append('}\n')
        stats['tasks'] += 1
        stats['regs'] += len(M.regs)
        stats['mems'] += len(M.mems)
        for k, v in M.skipped.items(): stats['skip:' + k] += v

    # ---- generator
    G.append('// Generated by vl2lotus2.py -- do not edit.\n#include "taskflow.h"\n'
             f'#include "{os.path.basename(prefix)}.h"\n\nusing namespace taskflow;\n')
    def gen_fn(name):
        M = mods[name]
        ro, rn = regout[name], regnet[name]
        reg2port = {r: o for o, r in M.regport.items()}
        params = [f"{'Reg' if nm in ro else 'Wire'}<{ctype(w)}>& {nm}"
                  for nm, w in M.ins + M.outs]
        G.append(f"static void gen_{name}(" + ', '.join(params) + ') {')
        for nm, w in M.locals:
            if nm in {r for r, _ in M.regs}: continue
            if nm in rn:
                G.append(f"    Reg<{ctype(w)}> {nm}({ctype(w) + '{}' if is_wide(w) else '0'});")
            else:
                G.append(f"    Wire<{ctype(w)}> {nm};")
        for nm, w in M.regs:
            if nm in reg2port: continue          # the port IS this register
            G.append(f"    Reg<{ctype(w)}> {nm}({ctype(w) + '{}' if is_wide(w) else '0'});")
        for nm, w, n in M.mems:
            G.append(f"    Reg<{name}_{nm}_t> {nm}({name}_{nm}_t{{}});")
        call = []
        regset = {r for r, _ in M.regs}
        for nm in sorted(M.memw): call.append(nm)
        for nm, _ in M.ins:
            if nm not in regset: call.append(nm)
        for nm in sorted(M.child_out):
            if nm not in regset: call.append(nm)
        for nm, _ in M.regs: call.append(reg2port.get(nm, nm))
        for nm, _ in M.outs:
            if nm not in M.regport: call.append(nm)
        for nm in sorted(M.child_in): call.append(nm)
        for nm, _ in M.regs: call.append(reg2port.get(nm, nm))
        if PROBE:
            for nm, _ in M.locals:
                if (nm not in regset and nm not in M.memw
                        and nm not in M.child_in and nm not in M.child_out):
                    call.append(nm)
        for nm in M.memregs: call.append(nm)
        if call:
            G.append(f"    task({name}_task,\n         " + ',\n         '.join(call) + ');')
        for iname, dn, conns in M.insts:
            if dn not in mods: continue
            sub = mods[dn]
            bymap = {p: (net, expr) for p, _, net, expr in conns}
            argl = []
            for p, pw in sub.ins + sub.outs:
                net, expr = bymap.get(p, (None, None))
                if net is not None:
                    argl.append(net)
                elif expr is not None:
                    k = f"{iname}__{p}_k"
                    G.append(f"    Reg<{ctype(pw)}> {k}({expr});   // constant port")
                    argl.append(k)
                else:
                    argl.append('/*unconnected*/')
            G.append(f"    gen_{dn}(" + ', '.join(argl) + f');  // {iname}')
        G.append('}\n')
    for name in order: gen_fn(name)
    G.append('int main() {\n    new_part_group();\n    new_coarse_group();')
    Mt = mods[top]
    for nm, w in Mt.ins + Mt.outs:
        if nm in regout[top]:
            G.append(f"    Reg<{ctype(w)}> {nm}({ctype(w) + '{}' if is_wide(w) else '0'});")
        else:
            G.append(f"    Wire<{ctype(w)}> {nm};")
    G.append(f"    gen_{top}(" + ', '.join(nm for nm, _ in Mt.ins + Mt.outs) + ');\n}')

    # ---- reference executor over the SAME task bodies.  If this matches
    #      Verilator cycle for cycle, the generated task bodies are correct;
    #      what stays unproven is the Reg/Wire wiring in the generator, and that
    #      part is structural: one Reg per flop, one Wire per net.
    S = ['// Generated by vl2lotus2.py -- reference executor for the generated tasks.',
         '#pragma once', '#include <cstdint>', '#include <array>', '#include <cstring>',
         '#include "' + os.path.basename(prefix) + '.h"', '']
    for name in order:
        M = mods[name]
        regset = {r for r, _ in M.regs}
        S.append('struct Sim_' + name + ' {')
        for nm, w in M.ins + M.outs + M.locals:
            if nm in regset or nm in M.memw: continue
            S.append('    ' + ctype(w) + ' ' + nm + ('{};' if is_wide(w) else ' = 0;'))
        for nm, w in M.regs:
            c = ctype(w)
            S.append('    ' + c + ' ' + nm + ('_q{}, ' + nm + '_d{};' if is_wide(w)
                                              else '_q = 0, ' + nm + '_d = 0;'))
        for nm, (ew, n) in sorted(M.memw.items()):
            S.append('    ' + name + '_' + nm + '_t ' + nm + '_q{}, ' + nm + '_d{};')
        kids = [(i, d) for i, d, _ in M.insts if d in mods]
        for i, d in kids:
            S.append('    Sim_' + d + ' ' + i + ';')
        S.append('    void comb() {')
        for nm in sorted(M.memw): S.append('        ' + nm + '_d = ' + nm + '_q;')
        call = []
        for nm in sorted(M.memw): call.append(nm + '_q')
        for nm, _ in M.ins:
            if nm not in regset: call.append(nm)
        for nm in sorted(M.child_out):
            if nm not in regset: call.append(nm)
        for nm, _ in M.regs: call.append(nm + '_q')
        for nm, _ in M.outs:
            if nm not in M.regport: call.append(nm)
        for nm in sorted(M.child_in): call.append(nm)
        for nm, _ in M.regs: call.append(nm + '_d')
        if PROBE:
            for nm, _ in M.locals:
                if (nm not in regset and nm not in M.memw
                        and nm not in M.child_in and nm not in M.child_out):
                    call.append(nm)
        for nm in M.memregs: call.append(nm + '_d')
        if call and emitted.get(name):
            S.append('        ' + name + '_task(' + ', '.join(call) + ');')
        # the port carries the register's value; the task no longer writes it
        for o, r in sorted(M.regport.items()):
            S.append('        ' + o + ' = ' + r + '_q;')
        for iname, dn, conns in M.insts:
            if dn not in mods: continue
            for pn, dr, net, expr in conns:
                if dr != 'in': continue
                src = net if net is not None else expr
                if src is None: continue
                S.append('        ' + iname + '.' + pn + ' = ' + src + ';')
            S.append('        ' + iname + '.comb();')
            for pn, dr, net, expr in conns:
                if net is None or dr != 'out': continue
                S.append('        ' + net + ' = ' + iname + '.' + pn + ';')
        S.append('    }')
        S.append('    void commit() {')
        for nm, _ in M.regs: S.append('        ' + nm + '_q = ' + nm + '_d;')
        for nm in M.memregs: S.append('        ' + nm + '_q = ' + nm + '_d;')
        for i, d in kids: S.append('        ' + i + '.commit();')
        S.append('    }')
        S.append('};')
        S.append('')
    S.append('struct Sim {')
    S.append('    Sim_' + top + ' top;')
    S.append('    int iters;')
    S.append('    Sim(int it = 16) : iters(it) {}')
    S.append('    void eval() { for (int i = 0; i < iters; ++i) top.comb(); }')
    S.append('    void tick() { eval(); top.commit(); }')
    S.append('};')
    open(prefix + '_sim.h', 'w').write('\n'.join(S))
    open(prefix + '.h', 'w').write('\n'.join(H))
    open(os.path.join(os.path.dirname(prefix), 'gen' + os.path.basename(prefix) + '.cpp'), 'w').write('\n'.join(G))
    return stats, len(reach)

def main():
    xml, top, prefix = sys.argv[1], sys.argv[2], sys.argv[3]
    root = ET.parse(xml).getroot()
    stats, nreach = emit(root, top, prefix)
    print(f"reachable modules : {nreach}")
    print(f"tasks emitted     : {stats['tasks']}")
    print(f"registers         : {stats['regs']}")
    print(f"memories (TODO)   : {stats['mems']}")
    print(f"wide (>64b) args forced to uint64_t : {stats['arg:wide']}")
    sk = {k: v for k, v in stats.items() if k.startswith('skip:')}
    if sk:
        print("skipped constructs:")
        for k, v in sorted(sk.items(), key=lambda kv: -kv[1])[:12]:
            print(f"  {k[5:]:<40} {v}")

main()

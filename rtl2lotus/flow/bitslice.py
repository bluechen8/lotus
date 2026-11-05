#!/usr/bin/env python3
"""Bit-slice wide values into 32-bit words.

A Lotus core is 32-bit, so a 256-bit value costs EIGHT registers as a single
edge.  `wnot(vb_array, 256)` -- one elementwise NOT -- therefore needs 8 in +
8 out = 16 registers and can never fit a 15-register task, no matter how the
partitioner groups things.  Sliced into words it becomes eight independent
2-register tasks.

Only nets whose every definition is elementwise (and whose wide operands are
themselves sliced) are split; anything else keeps its whole-value form, so the
transformation is safe to apply to whatever it happens to match.
"""
import re, collections

IDENT = re.compile(r'[A-Za-z_]\w*')
CONST_W = re.compile(r'^W<(\d+)>\{([^}]*)\}$')

# NOTE(claude): text that evaluates to a W<N>, i.e. a value wider than 64 bits.
# Every wide value the emitter prints is either a `W<N>{...}` aggregate or a
# call to one of the wide helpers, so the shape is enough to recognise one.
WIDE_TXT = re.compile(r'^(?:W<\d+>\{|w(?:or|and|xor|not|add|sub|mul|shl|shr|shrs|trim'
                      r'|resize|sextend|fromu|froms)[<(])')


def words(w):
    return (w + 31) // 32


def _args(e, fname):
    """split `f(a, b, ...)` -- or `f<N>(a, b, ...)`, since the emitter templates
    wtrim/wresize -- into its top-level arguments"""
    if not e.endswith(')'): return None
    if e.startswith(fname + '('):
        start = len(fname) + 1
    else:
        m = re.match(re.escape(fname) + r'<\d+>\(', e)
        if not m: return None
        start = m.end()
    inner, d, out, last = e[start:-1], 0, [], 0
    for i, ch in enumerate(inner):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif ch == '{': d += 1
        elif ch == '}': d -= 1
        elif ch == ',' and d == 0:
            out.append(inner[last:i].strip()); last = i + 1
    out.append(inner[last:].strip())
    return out


def _strip_outer(e):
    """inner text of `( ... )` -- only when the FIRST paren matches the LAST.
    `(uint8_t)(x) & (uint8_t)(y)` also starts with '(' and ends with ')', and
    blindly stripping them produced unbalanced garbage."""
    if not (e.startswith('(') and e.endswith(')')): return None
    d = 0
    for i, ch in enumerate(e):
        if ch == '(': d += 1
        elif ch == ')':
            d -= 1
            if d == 0: return e[1:-1] if i == len(e) - 1 else None
    return None


def _ternary(e):
    inner = _strip_outer(e)
    if inner is None: return None
    d, q, c = 0, -1, -1
    for i, ch in enumerate(inner):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif d == 0 and ch == '?' and q < 0 and i and inner[i - 1] == ' ': q = i
        elif d == 0 and ch == ':' and q >= 0 and c < 0 and inner[i - 1] == ' ': c = i
    if q < 0 or c < 0: return None
    return inner[:q - 1], inner[q + 2:c - 1], inner[c + 2:]


class Slicer:
    def __init__(self, F, QS, DS):
        self.F, self.QS, self.DS = F, QS, DS
        self.sliced = {}            # wide name -> number of words

    # ---- naming
    def wname(self, n, i):
        F, QS, DS = self.F, self.QS, self.DS
        for suf in (QS, DS):
            if n.endswith(suf):
                return f"{n[:-len(suf)]}__w{i}{suf}"
        return f"{n}__w{i}"

    def base_of(self, n):
        for suf in (self.QS, self.DS):
            if n.endswith(suf): return n[:-len(suf)]
        return n

    def width_of(self, n):
        return self.F.width.get(self.base_of(n), 0)

    def mask(self, expr, w, i):
        hi = w - 32 * i
        if hi >= 32: return expr
        return f"({expr} & 0x{(1 << hi) - 1:x}u)"

    # ---- dynamic shift amounts
    def wide_amt(self, k):
        """NOTE(claude): True when the shift amount `k` is itself WIDER than 64
        bits.  A plain `(uint32_t)(k)` does not compile then -- and when `k` is
        a net this slicer also splits, apply() rewrites the read into a
        `W<N>{...}` aggregate, so the cast gets an aggregate operand.  Radiance
        shifts by 95- and 4351-bit operands; the BOOM designs never do, which
        is why this only ever showed up there."""
        k = k.strip()
        if IDENT.fullmatch(k): return self.width_of(k) > 64
        return bool(WIDE_TXT.match(k))

    def amt_u(self, k):
        """the shift amount as a uint32_t (saturating when it is wide)"""
        return f"wamt({k.strip()})" if self.wide_amt(k) else f"(uint32_t)({k})"

    def amt_i(self, k):
        """the shift amount as an int32_t (saturating when it is wide)"""
        return f"(int32_t)wamt({k.strip()})" if self.wide_amt(k) else f"(int32_t)({k})"

    # ---- word extraction; returns None when the form is not elementwise
    def const_shift(self, a, i, w, ctx, depth):
        """wshl/wshr by a CONSTANT amount: a fixed re-indexing of the words"""
        x, k = a[0], a[1].strip().rstrip('uUlL')
        try: k = int(k, 0)
        except ValueError: return None
        return x, k

    def word(self, e, i, w, depth=0, ctx=None):
        if depth > 24: return None
        e = e.strip()
        N = words(w)
        m = CONST_W.match(e)
        if m:
            parts = [p.strip() for p in m.group(2).split(',')]
            return parts[i] if i < len(parts) else '0u'
        if IDENT.fullmatch(e):
            b = self.base_of(e)
            ew = self.width_of(e)
            if b in self.sliced:
                # an operand can be NARROWER than the result (a concat shifts a
                # short value into a wide one), so words past its end are zero
                return self.wname(e, i) if i < words(ew) else '0u'
            if ew <= 64:
                if i == 0: return e
                if ew <= 32: return '0u'
                if i == 1: return f"(uint32_t)(((unsigned long long){e}) >> 32)"
                return '0u'
            return None
        for f, op in (('wand', '&'), ('wor', '|'), ('wxor', '^')):
            a = _args(e, f)
            if a and len(a) == 2:
                x = self.word(a[0], i, w, depth + 1, ctx); y = self.word(a[1], i, w, depth + 1, ctx)
                return None if x is None or y is None else f"({x} {op} {y})"
        a = _args(e, 'wnot')
        if a and len(a) == 2:
            x = self.word(a[0], i, w, depth + 1, ctx)
            return None if x is None else self.mask(f"(~{x})", w, i)
        a = _args(e, 'wtrim')
        if a and len(a) == 2:
            x = self.word(a[0], i, w, depth + 1, ctx)
            return None if x is None else self.mask(x, w, i)
        for f in ('wresize', 'wfromu'):
            mm = re.match(r'^' + f + r'<\d+>\((.*)\)$', e, re.S)
            if mm:
                inner = mm.group(1)
                iw = self.width_of(inner) if IDENT.fullmatch(inner.strip()) else w
                if f == 'wfromu':
                    if i == 0: return f"(uint32_t)({inner})"
                    if i == 1: return f"(uint32_t)(((unsigned long long)({inner})) >> 32)"
                    return '0u'
                x = self.word(inner, i, w, depth + 1, ctx)
                return x if x is not None else ('0u' if 32 * i >= iw else None)
        # a wide value read out of a memory: the element is already a W<N>,
        # so word i is one more index
        m2 = re.match(r'^([A-Za-z_]\w*)\[(.+)\]$', e)
        if m2 and self.base_of(m2.group(1)) in self.F.mems:
            return f"{m2.group(1)}[{m2.group(2)}][{i}]"
        t = _ternary(e)
        if t:
            c, x, y = t
            # the condition is a select, not data: it is narrow-valued even
            # when it reads a wide net (`wsel64(x, 63, 1)`), and a wide net it
            # mentions is rebuilt inline, so no restriction is needed
            xw = self.word(x, i, w, depth + 1, ctx); yw = self.word(y, i, w, depth + 1, ctx)
            return None if xw is None or yw is None else f"({c} ? {xw} : {yw})"
        for f, sub in (('wshl', False), ('wshr', True)):
            a = _args(e, f)
            if a and len(a) >= 2:
                cs = self.const_shift(a, i, w, ctx, depth)
                if cs:
                    x, k = cs
                    ws, bs = k // 32, k % 32
                    if not sub:                       # left shift
                        src, src2 = i - ws, i - ws - 1
                    else:                             # right shift
                        src, src2 = i + ws, i + ws + 1
                    def gw(j):
                        if j < 0 or j >= N: return '0u'
                        r = self.word(x, j, w, depth + 1, ctx)
                        return None if r is None else r
                    lo = gw(src)
                    if lo is None: return None
                    if bs == 0: return self.mask(lo, w, i)
                    hi = gw(src2)
                    if hi is None: return None
                    if not sub:
                        expr = f"(({lo} << {bs}) | ({hi} >> {32 - bs}))"
                    else:
                        expr = f"(({lo} >> {bs}) | ({hi} << {32 - bs}))"
                    return self.mask(expr, w, i)
        for f, op in (('wadd', '+'), ('wsub', '-')):
            a = _args(e, f)
            if a and len(a) == 3 and ctx is not None:
                # a real carry chain: word i needs the carry out of word i-1,
                # which becomes a one-bit net of its own
                xs = [self.word(a[0], j, w, depth + 1, ctx) for j in range(i + 1)]
                ys = [self.word(a[1], j, w, depth + 1, ctx) for j in range(i + 1)]
                if any(v is None for v in xs + ys): return None
                name, extra = ctx
                for j in range(i + 1):
                    cy = f"{name}__cy{j}"
                    if cy in extra: continue
                    prev = '0ull' if j == 0 else f"{name}__cy{j - 1}"
                    body = (f"(((unsigned long long){xs[j]}) {op} {ys[j]} {op} {prev})"
                            if op == '+' else
                            f"(((unsigned long long){xs[j]}) - {ys[j]} - {prev})")
                    extra[cy] = (1, f"(uint32_t)(({body} >> 32) & 1ull)")
                prev = '0ull' if i == 0 else f"{name}__cy{i - 1}"
                body = (f"(((unsigned long long){xs[i]}) {op} {ys[i]} {op} {prev})"
                        if op == '+' else
                        f"(((unsigned long long){xs[i]}) - {ys[i]} - {prev})")
                return self.mask(f"(uint32_t){body}", w, i)
        # variable-amount shift: word i needs a dynamically selected source
        # word, so build a mux over the operand's words
        for f, right in (('wshr', True), ('wshl', False)):
            a = _args(e, f)
            if a and len(a) >= 2:
                x = a[0].strip()
                if not IDENT.fullmatch(x): continue
                if self.base_of(x) not in self.sliced: continue
                xw = self.width_of(x)
                XN = words(xw)
                if XN == 0: continue
                k = a[1].strip()
                ka = self.amt_u(k)
                # NOTE(claude): the `& 31u` on the COMPLEMENTARY shift below.
                # `bs` is 0..31, so `32 - bs` reaches 32, which is undefined on
                # a uint32_t.  The `(bs == 0u) ? lo : body` guard made that arm
                # unreachable -- until split_wide_exprs hoists the body into a
                # temporary of its own, which is then evaluated unconditionally.
                # Radiance has 15 of those, each with a provably-zero `bs`, and
                # -Werror is on for generated code.  Masking is exact: the two
                # forms differ only when bs == 0, and the guard discards the
                # value then.
                ws, bs = f"({ka} >> 5)", f"({ka} & 31u)"
                def mux(off):
                    acc = '0u'
                    for j in range(XN - 1, -1, -1):
                        src = (i + j + off) if right else (i - j - off)
                        v = self.wname(x, src) if 0 <= src < XN else '0u'
                        acc = f"(({ws} == {j}u) ? {v} : {acc})"
                    return acc
                lo, hi = mux(0), mux(1)
                if right:
                    body = f"(({lo} >> {bs}) | ({hi} << ((32u - {bs}) & 31u)))"
                else:
                    body = f"(({lo} << {bs}) | ({hi} >> ((32u - {bs}) & 31u)))"
                return self.mask(f"(({bs} == 0u) ? {lo} : {body})", w, i)
        # sign-extend a WIDE value: words below the sign bit pass through, the
        # partial top word is filled above it, higher words are all sign
        a = _args(e, 'wsextend')
        if a and len(a) == 3:
            x = a[0].strip()
            try: vb = int(a[1].strip().rstrip('uU'))
            except ValueError: return None
            XN, tb = words(vb), (vb - 1) % 32
            tw = self.word(x, XN - 1, w, depth + 1, ctx)
            if tw is None: return None
            fill = f"((({tw} >> {tb}u) & 1u) ? 0xffffffffu : 0u)"
            if i < XN - 1:
                v = self.word(x, i, w, depth + 1, ctx)
                return None if v is None else self.mask(v, w, i)
            if i == XN - 1:
                if tb + 1 >= 32: return self.mask(tw, w, i)
                keep = (1 << (tb + 1)) - 1
                return self.mask(f"(({tw} & 0x{keep:x}u) | ({fill} & 0x{(~keep) & 0xffffffff:x}u))", w, i)
            return self.mask(fill, w, i)
        # sign-extend a narrow value into a wide one
        a = _args(e, 'wfroms')
        if a and len(a) == 3:
            v = a[0].strip()
            try: vb = int(a[1].strip().rstrip('uU'))
            except ValueError: return None
            sgn = f"((uint32_t)((((unsigned long long)({v})) >> {vb - 1}) & 1ull))"
            fill = f"({sgn} ? 0xffffffffu : 0u)"
            if i == 0:
                body = (f"(uint32_t)vsext<int32_t>({v}, {vb})" if vb <= 32
                        else f"(uint32_t)({v})")
                return self.mask(body, w, i)
            if i == 1 and vb > 32:
                return self.mask(
                    f"(uint32_t)(((unsigned long long)vsext<long long>({v}, {vb})) >> 32)", w, i)
            return self.mask(fill, w, i)
        # schoolbook multiply.  Product a[j]*b[k] contributes its low half to
        # word j+k and its high half to word j+k+1; summing the halves
        # separately keeps every partial sum inside 64 bits, and the carry out
        # of word m is at most 2m+1, so it fits a 32-bit net.
        a = _args(e, 'wmul')
        if a and len(a) == 3 and ctx is not None:
            def wa(src, j):
                if j >= N: return '0u'
                return self.word(src, j, w, depth + 1, ctx)
            xs = [wa(a[0], j) for j in range(N)]
            ys = [wa(a[1], j) for j in range(N)]
            if any(v is None for v in xs + ys): return None
            name, extra = ctx

            def partial(m):
                lo = [f"((uint64_t){xs[j]} * {ys[m - j]}) & 0xffffffffull"
                      for j in range(m + 1) if m - j < N and j < N]
                hi = [f"(((uint64_t){xs[j]} * {ys[m - 1 - j]}) >> 32)"
                      for j in range(m) if m - 1 - j >= 0 and m - 1 - j < N and j < N]
                terms = lo + hi + ([f"(uint64_t){name}__mc{m - 1}"] if m else [])
                return "(" + " + ".join(terms or ['0ull']) + ")"

            for m in range(i):
                cy = f"{name}__mc{m}"
                if cy not in extra:
                    extra[cy] = (32, f"(uint32_t)({partial(m)} >> 32)")
            return self.mask(f"(uint32_t)({partial(i)})", w, i)
        # hardfloat's round mask: `(1 << (bits-1)) >>> k` sign-extends a single
        # top bit, giving ones from bit (bits-1-k) upward.  Closed form, no mux.
        a = _args(e, 'wshrs')
        if a and len(a) == 3:
            cm = CONST_W.match(a[0].strip())
            if cm:
                parts = [p.strip() for p in cm.group(2).split(',')]
                try: val = sum(int(p.rstrip('uU'), 0) << (32 * j) for j, p in enumerate(parts))
                except ValueError: val = None
                try: ow = int(a[2].strip().rstrip('uU'))
                except ValueError: ow = w
                if val is not None and val == (1 << (ow - 1)):
                    k, lo = a[1].strip(), 32 * i
                    T = f"((int32_t){ow - 1} - {self.amt_i(k)})"
                    expr = (f"(({T} <= (int32_t){lo}) ? 0xffffffffu"
                            f" : (({T} >= (int32_t){lo + 32}) ? 0u"
                            f" : (uint32_t)(~((1u << ((uint32_t)({T}) - {lo}u)) - 1u))))")
                    return self.mask(expr, w, i)
        # arithmetic variable-amount right shift: like wshr, but words above
        # the operand's sign bit are filled with copies of it
        a = _args(e, 'wshrs')
        if a and len(a) == 3:
            x, k = a[0].strip(), a[1].strip()
            try: ow = int(a[2].strip().rstrip('uU'))
            except ValueError: ow = w
            if IDENT.fullmatch(x) and self.base_of(x) in self.sliced and words(ow) == N:
                top, tb = N - 1, (ow - 1) % 32
                sign = f"(({self.wname(x, top)} >> {tb}u) & 1u)"
                fill = f"({sign} ? 0xffffffffu : 0u)"
                def sw(j):
                    if j < 0: return '0u'
                    if j >= N: return fill
                    if j < top: return self.wname(x, j)
                    # the top word is only partly valid: fill above the sign bit
                    keep = (1 << (tb + 1)) - 1
                    return (f"(({self.wname(x, top)} & 0x{keep:x}u) | ({fill} & 0x{(~keep) & 0xffffffff:x}u))"
                            if tb + 1 < 32 else self.wname(x, top))
                ka = self.amt_u(k)
                ws, bs = f"({ka} >> 5)", f"({ka} & 31u)"
                def mux(off):
                    acc = fill
                    for j in range(N - 1, -1, -1):
                        acc = f"(({ws} == {j}u) ? {sw(i + j + off)} : {acc})"
                    return acc
                lo, hi = mux(0), mux(1)
                body = f"(({lo} >> {bs}) | ({hi} << ((32u - {bs}) & 31u)))"
                return self.mask(f"(({bs} == 0u) ? {lo} : {body})", w, i)
        # one-hot generation: wshl(<constant>, k, W)
        a = _args(e, 'wshl')
        if a and len(a) == 3 and CONST_W.match(a[0]) and IDENT.fullmatch(a[1].strip()):
            cw = self.word(a[0], 0, w)
            if cw in ('0x1u', '1u', '0x1', '1'):
                k = a[1].strip()
                lo, hi = 32 * i, 32 * (i + 1)
                ka = self.amt_u(k)
                return (f"(({ka} >= {lo}u && {ka} < {hi}u)"
                            f" ? (uint32_t)(1u << ({ka} - {lo}u)) : 0u)")
        return None

    # ---- decide what can be sliced
    def plan(self, min_bits=65):
        import os
        # NOTE(claude): the 65-bit default leaves 64-bit buses UNSLICED, and on a
        # gate-level netlist that creates FALSE COMBINATIONAL LOOPS: dependencies
        # are tracked per NET, so a 64-bit bus whose bit[7] feeds X while X feeds
        # bit[22] looks like `bus -> X -> bus`.  yosys reports 0 SCCs on the same
        # netlist because it works per BIT.  rocket21-1c/6-LUT hit exactly this on
        # io_dmem_resp_bits_data and lotus_exec rejected the graph as cyclic.
        min_bits = int(os.environ.get('SLICE_MIN_BITS', min_bits))
        only = os.environ.get('SLICE_W')
        F = self.F
        cand = {n for n, w in F.width.items()
                if w >= min_bits and n not in F.mems
                and (n in F.assigns or n in F.regs)}
        cand -= {n for n, _ in F.top_out}
        cand -= {n for n, _ in F.top_in}
        if only:
            ws = {int(x) for x in only.split(',')}
            cand = {n for n in cand if F.width[n] in ws}
        drop = os.environ.get('SLICE_DROP')
        if drop:
            cand = {n for n in cand if not any(d in n for d in drop.split(','))}
        self.sliced = {n: words(F.width[n]) for n in cand}
        changed = True
        while changed:
            changed = False
            for n in list(self.sliced):
                w = F.width[n]
                exprs = ([a[3] for a in F.assigns.get(n, ())
                          if a[0] is None and a[1] is None]
                         if n in F.assigns else
                         [a[3] for a in F.regseq.get(n, ()) if a[0] is None and a[1] is None])
                nassign = len(F.assigns.get(n, ())) if n in F.assigns else len(F.regseq.get(n, ()))
                ok = bool(exprs) and len(exprs) == nassign
                if ok:
                    for e in exprs:
                        if any(self.word(e, i, w, ctx=('probe', {})) is None
                               for i in range(words(w))):
                            ok = False; break
                if not ok:
                    del self.sliced[n]; changed = True
        return self.sliced

    # ---- rewrite F in place
    def apply(self):
        F, QS = self.F, self.QS
        if not self.sliced: return 0
        # only real nets count as dependencies -- the emitted words contain
        # casts like `(unsigned long long)`, and `long` is not a signal
        # Build the name set ONCE, including the slices that are about to be
        # created -- computing it lazily dropped reads of a register slice that
        # had not been split yet, depending on dict order.
        ns = set(F.width) | {r + QS for r in F.regs} | {m + QS for m in F.mems}
        for n0, N0 in self.sliced.items():
            for i0 in range(N0):
                ns.add(self.wname(n0, i0))
                if n0 in F.regs: ns.add(self.wname(n0, i0) + QS)

        def known(e):
            return {t for t in IDENT.findall(e or '') if t in ns}
        for n, N in self.sliced.items():
            w = F.width[n]
            for i in range(N):
                F.width[self.wname(n, i)] = min(32, w - 32 * i)

        sub = {}
        for n, N in list(self.sliced.items()):
            w = F.width[n]
            extra = {}
            if n in F.regs:
                for i in range(N):
                    nm = self.wname(n, i)
                    F.regs[nm] = F.width[nm]
                    for (idx, lsb, ww, rhs, guard) in F.regseq[n]:
                        e = self.word(rhs, i, w, ctx=(nm, extra))
                        F.regseq[nm].append((idx, lsb, F.width[nm], e, guard))
                        F.regdeps[nm] |= known(e)
                        if guard: F.regdeps[nm] |= known(guard)
                del F.regs[n]; F.regseq.pop(n, None); F.regdeps.pop(n, None)
                # whoever still wants the whole flop gets it rebuilt from words
                # Inline, not a gather NET: one task rebuilding the whole
                # value would need N inputs and an N-register output.  Inlined,
                # each consumer reads only the words it is given.
                parts = ', '.join(self.wname(n, i) + QS for i in range(N))
                sub[n + QS] = f"W<{N}>{{{parts}}}"
            else:
                src = list(F.assigns[n])
                for i in range(N):
                    nm = self.wname(n, i)
                    for (idx, lsb, ww, rhs) in src:
                        e = self.word(rhs, i, w, ctx=(nm, extra))
                        F.assigns[nm].append((idx, lsb, F.width[nm], e))
                        F.deps[nm] |= known(e)
                parts = ', '.join(self.wname(n, i) for i in range(N))
                del F.assigns[n]; F.deps.pop(n, None)
                sub[n] = f"W<{N}>{{{parts}}}"
            for cn, (cw, ce) in extra.items():      # carry bits of a sliced add
                F.width[cn] = cw
                ns.add(cn)                          # created DURING apply, so
                F.assigns[cn] = [(None, None, cw, ce)]   # the name set is live
            for cn, (cw, ce) in extra.items():
                F.deps[cn] = known(ce)

        if True:
            # NOTE(claude): same fix as copy_propagate -- one regex with an
            # alternative per substitution scans alternatives linearly, which
            # is hours on largeboom-8c.  The \b...\b guards only matched whole
            # identifiers, so tokenise and look each up: O(1) per token.
            _TOKID = re.compile(r'[A-Za-z_]\w*')
            rep = ((lambda t: _TOKID.sub(lambda m: sub.get(m.group(0), m.group(0)), t) if t else t)
                   if sub else (lambda t: t))
            for d in (F.assigns,):
                for k in list(d):
                    d[k] = [(a, b, c, rep(e)) for (a, b, c, e) in d[k]]
            for k in list(F.regseq):
                F.regseq[k] = [(a, b, c, rep(e), rep(g)) for (a, b, c, e, g) in F.regseq[k]]
            for k in list(F.assigns):
                F.deps[k] = set()
                for (_a, _b, _c, e) in F.assigns[k]:
                    F.deps[k] |= known(e) | known(_a) | known(_b)
                F.deps[k].discard(k)
            for k in list(F.regseq):
                F.regdeps[k] = set()
                for (_a, _b, _c, e, g) in F.regseq[k]:
                    F.regdeps[k] |= known(e) | known(g) | known(_a) | known(_b)
        return len(self.sliced)

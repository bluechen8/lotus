"""Constant propagation over the emitted C++ expressions.

A net whose value is known at compile time must not be a task argument: it would
take an argument register and be sent again every simulated cycle.  fold() bakes
such values into the expressions that read them.  RTL is full of them: tied-off
ports, rounding modes, and the zero words of a value that was cut into lanes.

The expressions are a small, fully parenthesised subset of C++ (plus the helpers
of wide.h).  Each one is parsed, evaluated with the C++ type of every
subexpression, and printed back.  Replacing text alone is not enough: it leaves
`0 && x`, which clang rejects under -Werror, and it misses values that only
become constant through other constants.  An expression outside the subset is left
as it is, so an unknown construct costs an optimization, never correctness.
"""
import re

from flatten import V, Unsupported

# Types: 'bool', 'i8'..'i64', 'u8'..'u64', or an int N for W<N>.
_TYPES = {'bool': 'bool', 'int8_t': 'i8', 'int16_t': 'i16', 'int32_t': 'i32', 'int': 'i32',
          'long long': 'i64', 'int64_t': 'i64', 'uint8_t': 'u8', 'uint16_t': 'u16',
          'uint32_t': 'u32', 'unsigned': 'u32', 'unsigned long long': 'u64', 'uint64_t': 'u64'}
_TNAMES = '|'.join(sorted(_TYPES, key=len, reverse=True))
_NAMES = {'bool': 'bool', 'i8': 'int8_t', 'i16': 'int16_t', 'i32': 'int32_t', 'i64': 'long long',
          'u8': 'uint8_t', 'u16': 'uint16_t', 'u32': 'uint32_t', 'u64': 'unsigned long long'}
_TOKEN = re.compile(
    r'\s*(?:(?P<cast>\((?:' + _TNAMES + r')\))'
    r'|(?P<call>[A-Za-z_]\w*(?:<[\w ]+>)?(?=[({]))'
    r'|(?P<id>[A-Za-z_]\w*)'
    r'|(?P<num>0[xX][0-9a-fA-F]+|\d+)(?P<sfx>[uUlL]*)(?!\w)'
    r'|(?P<op><<|>>|&&|\|\||[=!<>]=|[-+*/%&|^~!<>?:,(){}\[\]]))')
_PREC = [('||',), ('&&',), ('|',), ('^',), ('&',), ('==', '!='), ('<', '>', '<=', '>='),
         ('<<', '>>'), ('+', '-'), ('*', '/', '%')]
_LEVEL = {op: i for i, ops in enumerate(_PREC) for op in ops}


# ---------------------------------------------------------------- C++ types
def _bits(t):
    return 32 * t if isinstance(t, int) else 1 if t == 'bool' else int(t[1:])


def _wrap(v, t):
    """value of `v` converted to type `t`"""
    if t == 'bool': return int(v != 0)
    v &= (1 << _bits(t)) - 1
    if not isinstance(t, int) and t[0] == 'i' and v >> (_bits(t) - 1): v -= 1 << _bits(t)
    return v


def _promote(t):
    if t is None or isinstance(t, int): return t
    return 'i32' if _bits(t) < 32 else t


def _conv(a, b):
    """usual arithmetic conversions; None when a type is unknown"""
    if not (isinstance(a, str) and isinstance(b, str)): return None
    return max(_promote(a), _promote(b), key=lambda t: (_bits(t), t[0] == 'u'))


def _unsigned(t):
    return isinstance(t, str) and t[0] in 'ub'


def _type_of_width(w):
    return V.nwords(w) if w > 64 else _TYPES[V.ctype(w)]


# ------------------------------------------------------------------ parsing
class Node:
    """`kind`: const | id | un | bin | sel | cast | soft | call | list | index.
    `val` is set only on const; `text` is what a const was read from, if a name."""
    __slots__ = ('kind', 'type', 'op', 'args', 'val', 'text')

    def __init__(self, kind, type_, op=None, args=(), val=None, text=None):
        self.kind, self.type, self.op, self.args, self.val, self.text = kind, type_, op, args, val, text


def _const(v, t):
    return Node('const', t, val=_wrap(v, t))


class _Parser:
    """Recursive descent that simplifies as it builds."""

    def __init__(self, text, lookup):
        self.lookup, self.toks, i = lookup, [], 0
        text = text.rstrip()
        while i < len(text):
            m = _TOKEN.match(text, i)
            if not m: raise Unsupported(text[i:i + 20])
            kind = 'num' if m.lastgroup == 'sfx' else m.lastgroup
            self.toks.append((kind, m.group(kind), m.group('sfx'))); i = m.end()
        self.toks.append((None, None, None))              # end mark
        self.i = 0

    def peek(self):
        return self.toks[self.i][1]

    def take(self, want=None):
        t = self.toks[self.i][1]
        if t is None or (want and t != want): raise Unsupported(f'expected {want}, got {t}')
        self.i += 1
        return t

    def parse(self):
        e = self.ternary()
        if self.peek() is not None: raise Unsupported('trailing text')
        return e

    def ternary(self):
        c = self.binary(0)
        if self.peek() != '?': return c
        self.take(); a = self.ternary(); self.take(':')
        return _select(c, a, self.ternary())

    def binary(self, lvl):
        a = self.unary()
        while _LEVEL.get(op := self.toks[self.i][1], -1) >= lvl:
            self.i += 1
            a = _binary(op, a, self.binary(_LEVEL[op] + 1))
        return a

    def unary(self):
        kind, t, _ = self.toks[self.i]
        if t is None: raise Unsupported('unexpected end')
        if kind == 'cast':
            self.i += 1
            return _cast(_TYPES[t[1:-1]], self.unary())
        if t in ('~', '!', '-'):
            self.i += 1
            return _unary(t, self.unary())
        e = self.primary()
        while self.peek() == '[':
            self.take(); i = self.ternary(); self.take(']')
            if e.kind != 'id': raise Unsupported('index of an expression')
            e = Node('index', self.lookup.element(e.op), e.op, (i,))
        return e

    def items(self, close):
        out = []
        while self.peek() != close:
            out.append(self.ternary())
            if self.peek() != close: self.take(',')
        self.take(close)
        return tuple(out)

    def primary(self):
        kind, v, s = self.toks[self.i]; self.i += 1
        if kind == 'num':
            s = s.lower()
            hexa = v[:2].lower() == '0x'; v = int(v, 16 if hexa else 10)
            for t in {'': ('i32', 'u32', 'i64', 'u64') if hexa else ('i32', 'i64'), 'u': ('u32', 'u64'),
                      'll': ('i64',), 'ull': ('u64',), 'llu': ('u64',)}.get(s, ()):
                if _wrap(v, t) == v: return _const(v, t)
            raise Unsupported('literal')
        if kind == 'id':
            return self.lookup.name(v)
        if kind == 'call':
            fn = v
            if self.take() == '{':
                w = re.fullmatch(r'W<(\d+)>', fn)
                if not w: raise Unsupported(fn)
                return _list(int(w.group(1)), self.items('}'))
            return _call(fn, self.items(')'))
        if v == '(':
            e = self.ternary(); self.take(')')
            return e
        raise Unsupported(v)


# --------------------------------------------------------------- simplifying
# Each builder returns the simplest node with the same value and the same type.
def _as(e, t):
    """`e` where an expression of type `t` stood"""
    if e.type == t: return e
    if e.kind == 'const': return _const(e.val, t)
    # u8 in place of the int it promotes to: only a template argument can tell
    # the difference, so the cast is printed only there
    return Node('soft' if _promote(e.type) == t else 'cast', t, args=(e,))


def _cast(t, e):
    if e.kind == 'const' and not isinstance(e.type, int): return _const(e.val, t)
    return Node('cast', t, args=(e,))


def _store(e, *types):
    """`e` as the right-hand side of an assignment, converted to each of `types` in turn.
    C++ converts a constant anyway, but clang rejects a conversion that changes the
    value unless it is explicit."""
    if isinstance(e.type, int) or isinstance(types[-1], int): return e
    if e.kind == 'const':
        for t in types:
            if _wrap(e.val, t) != e.val: e = _const(e.val, t)
    elif e.kind == 'sel' and e.type is not None:
        if e.type != types[0]: types = (e.type, *types)       # both arms become this first
        return Node('sel', e.type, args=(e.args[0], *(_store(x, *types) for x in e.args[1:])))
    return e


def _unary(op, e):
    if isinstance(e.type, int): raise Unsupported('unary on a wide value')
    t = 'bool' if op == '!' else _promote(e.type)
    if e.kind != 'const': return Node('un', t, op, (e,))
    return _const(e.val == 0 if op == '!' else ~e.val if op == '~' else -e.val, t)


def _truth(e):
    if e.type == 'bool': return e
    return Node('bin', 'bool', '!=', (e, _const(0, 'i32')))


def _select(c, a, b):
    t = a.type if a.type == b.type else _conv(a.type, b.type)
    if c.kind != 'const': return Node('sel', t, args=(c, a, b))
    e = a if c.val else b
    if t is None and e.type is not None: raise Unsupported('type of ?:')
    return _as(e, t)


def _binary(op, a, b):
    ca, cb = a.kind == 'const', b.kind == 'const'
    if isinstance(a.type, int) or isinstance(b.type, int): raise Unsupported('operator on a wide value')
    if op in ('&&', '||'):
        for x, y in ((a, b), (b, a)):
            if x.kind == 'const':
                if (x.val != 0) == (op == '||'): return _const(op == '||', 'bool')
                return _const(y.val != 0, 'bool') if y.kind == 'const' else _truth(y)
        return Node('bin', 'bool', op, (a, b))
    ct = _conv(a.type, b.type)
    if op in ('==', '!=', '<', '>', '<=', '>='):
        if ca and cb:
            x, y = _wrap(a.val, ct), _wrap(b.val, ct)
            return _const({'==': x == y, '!=': x != y, '<': x < y, '>': x > y,
                           '<=': x <= y, '>=': x >= y}[op], 'bool')
        # nothing unsigned is below zero (clang warns about asking)
        if cb and b.val == 0 and _unsigned(a.type) and op in ('<', '>='): return _const(op == '>=', 'bool')
        if ca and a.val == 0 and _unsigned(b.type) and op in ('>', '<='): return _const(op == '<=', 'bool')
        return Node('bin', 'bool', op, (a, b))
    if op in ('<<', '>>'):
        t = _promote(a.type)
        if ca and cb and 0 <= b.val < _bits(t):
            return _const(a.val << b.val if op == '<<' else a.val >> b.val, t)
        if ca and a.val == 0: return _const(0, t)
        if cb and b.val == 0: return _as(a, t)
        return Node('bin', t, op, (a, b))
    if ct is None: return Node('bin', None, op, (a, b))
    if ca and cb:
        x, y = _wrap(a.val, ct), _wrap(b.val, ct)
        if op in '/%':
            if x < 0 or y <= 0: raise Unsupported('division')
            v = x // y if op == '/' else x % y
        else:
            v = {'&': x & y, '|': x | y, '^': x ^ y, '+': x + y, '-': x - y, '*': x * y}[op]
        if ct[0] == 'i' and _wrap(v, ct) != v: raise Unsupported('signed overflow')
        return _const(v, ct)
    if op in '&*' and (ca and a.val == 0 or cb and b.val == 0): return _const(0, ct)
    if op in '|^+' and ca and a.val == 0: return _as(b, ct)
    if op in '|^+-' and cb and b.val == 0: return _as(a, ct)
    return Node('bin', ct, op, (a, b))


def _list(n, items):
    if len(items) <= n and all(e.kind == 'const' for e in items):
        return _const(sum(_wrap(e.val, 'u32') << (32 * i) for i, e in enumerate(items)), n)
    items = tuple(_store(e, 'u32') for e in items)
    return Node('list', n, args=items)


def _signed(v, bits):
    if not 0 < bits: raise Unsupported('sign bit')
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def _low(v, bits):
    return v & ((1 << bits) - 1)


# helper of wide.h -> (its type, its value on constants or None if not evaluated).
# Type 'arg': the type of its first argument; 'tmpl': W<its template argument>.
_WIDE = {
    'wand': ('arg', lambda a, b: a & b),
    'wor': ('arg', lambda a, b: a | b),
    'wxor': ('arg', lambda a, b: a ^ b),
    'wnot': ('arg', lambda a, bits: _low(~a, bits)),
    'wtrim': ('arg', _low),
    'wadd': ('arg', lambda a, b, bits: _low(a + b, bits)),
    'wsub': ('arg', lambda a, b, bits: _low(a - b, bits)),
    'wmul': ('arg', lambda a, b, bits: _low(a * b, bits)),
    'wshl': ('arg', lambda a, k, bits: _low(a << k, bits) if k < bits else 0),
    'wshr': ('arg', lambda a, k: a >> k),
    'wshrs': ('arg', None),
    'wresize': ('tmpl', lambda a: a),
    'wfromu': ('tmpl', lambda a: a),
    'wfroms': ('tmpl', None),
    'wsextend': ('tmpl', None),
    'wsel64': ('u64', lambda a, lsb, w: _low(a >> lsb, min(w, 64))),
    'wlow': ('u64', lambda a: a),
    'wamt': ('u32', None),
    'weq': ('bool', lambda a, b: a == b),
    'wlt': ('bool', lambda a, b: a < b),
    'wlts': ('bool', lambda a, b, bits: _signed(a, bits) < _signed(b, bits)),
    'wredor': ('bool', lambda a: a != 0),
    'wredand': ('bool', None),
}


def _call(fn, args):
    m = re.fullmatch(r'(\w+?)(?:<([\w ]+)>)?', fn)
    name, tmpl = m.group(1), m.group(2)
    # shift amounts, bit positions and widths are `unsigned` parameters; the value
    # wfromu() widens is a uint64_t
    args = tuple(_const(e.val, 'u64' if name in ('wfromu', 'wfroms') and i == 0 else 'u32')
                 if e.kind == 'const' and not isinstance(e.type, int)
                 and (i or name in ('wfromu', 'wfroms')) else e for i, e in enumerate(args))
    consts = all(e.kind == 'const' for e in args)
    t0 = args[0].type if args else None
    if name in ('vshl', 'vshr') and len(args) == 2 and isinstance(t0, str):
        x, k = args
        if k.kind == 'const' and k.val == 0: return x
        if x.kind == 'const' and x.val == 0: return _const(0, t0)
        if consts:
            v = 0 if k.val >= max(8, _bits(t0)) else x.val << k.val if name == 'vshl' else x.val >> k.val
            return _const(v, t0)
        return Node('call', t0, fn, args)
    if name in ('vsext', 'vshrs') and tmpl in _TYPES and isinstance(t0, str):
        s = _TYPES[tmpl]; t = s if name == 'vsext' else t0
        if consts and _unsigned(t0) and t0 != 'bool':
            bits = args[-1].val; v = _signed(args[0].val, bits)
            if name == 'vsext': return _const(v, s)
            return _const((v >> min(args[1].val, 63)) & ((1 << min(bits, _bits(s))) - 1), t0)
        return Node('call', t, fn, args)
    if name == 'wsel64' and len(args) == 3 and args[1].kind == args[2].kind == 'const':
        x, lsb, w = args[0], args[1].val, min(args[2].val, 64)
        if x.kind == 'list' and w > 0:
            # every word it reads is known, although the whole value is not
            read = x.args[lsb // 32:(lsb + w - 1) // 32 + 1]
            part = _list(len(read), read)
            if part.kind == 'const': return _const(part.val >> (lsb % 32) & ((1 << w) - 1), 'u64')
    t, value = _WIDE.get(name, (None, None))
    if t == 'arg': t = t0
    elif t == 'tmpl': t = int(tmpl)
    if consts and value: return _const(value(*(e.val for e in args)), t)
    return Node('call', t, fn, args)


# ------------------------------------------------------------------ printing
def _literal(v, t):
    if isinstance(t, int):
        return f'W<{t}>{{' + ', '.join(f'0x{v >> (32 * i) & 0xffffffff:x}u' for i in range(t)) + '}'
    if t in ('u32', 'u64'): return f'0x{v:x}' + ('u' if t == 'u32' else 'ull')
    if t == 'i32' and v >= 0: return str(v)
    if t == 'bool': return str(v)
    if t[0] == 'u': return f'(({_NAMES[t]})0x{v:x}u)'
    return f'(({_NAMES[t]}){_literal(_wrap(v, "u" + t[1:]), "u64")})'


def _exact(e):
    """print `e` where its exact C++ type matters"""
    if e.kind == 'soft': return f'({_NAMES[e.type]})({show(e.args[0])})'
    if e.kind == 'const' and e.type == 'bool': return 'true' if e.val else 'false'
    return show(e)


def show(e):
    if e.kind == 'const': return e.text or _literal(e.val, e.type)
    if e.kind == 'id': return e.op
    a = [(_exact if e.kind in ('call', 'sel') else show)(x) for x in e.args]
    if e.kind == 'soft': return a[0]
    if e.kind == 'un': return f'({e.op}{a[0]})'
    if e.kind == 'bin': return f'({a[0]} {e.op} {a[1]})'
    if e.kind == 'sel': return f'({a[0]} ? {a[1]} : {a[2]})'
    if e.kind == 'cast': return f'({_NAMES[e.type]})' + (a[0] if _grouped(e.args[0]) else f'({a[0]})')
    if e.kind == 'index': return f'{e.op}[{a[0]}]'
    if e.kind == 'list': return f'W<{e.type}>{{' + ', '.join(a) + '}'
    return f'{e.op}(' + ', '.join(a) + ')'


def _grouped(e):
    """does show() put parentheses around `e`?"""
    return _grouped(e.args[0]) if e.kind == 'soft' else e.kind in ('un', 'bin', 'sel')


# -------------------------------------------------------------- the design
class _Design:
    """what the parser asks about names"""

    def __init__(self, F, qs, ds):
        self.F, self.qs, self.ds = F, qs, ds
        self.consts = {}                                  # net -> const Node

    def base(self, n):
        return n[:-len(self.qs)] if n.endswith((self.qs, self.ds)) else n

    def name(self, n):
        c = self.consts.get(n)
        if c is not None: return c
        b = self.base(n)
        w = None if b in self.F.mems else self.F.width.get(n, self.F.width.get(b))
        return Node('id', None if w is None else _type_of_width(w), n)

    def element(self, n):
        b = self.base(n)
        return _type_of_width(self.F.mems[b][0]) if b in self.F.mems else None

    def simplify(self, text):
        try:
            return _Parser(text, self).parse()
        except Unsupported:
            return None


# `x & 0` and `0 & x`, which need no constant net to be worth a look; two patterns that
# start with a literal are 20 times faster than one
_ZERO_R = re.compile(r'& \(*(?:0x0+(?:u|ull)|0u(?:ll)?)\b')
_ZERO_L = re.compile(r'0(?<!\w0)(?:x0+(?:u|ull)|u(?:ll)?)\b\)* &')
_WORD = re.compile(r'[A-Za-z_]\w*')


def fold(F, qs, ds):
    """Evaluate every constant net and bake it into its readers.

    Returns how many nets no longer have a reader; prune_dead() removes them.  A
    constant wider than 64 bits keeps its net (it is passed by pointer), but the
    narrow values read out of it are folded."""
    D = _Design(F, qs, ds)
    known = set(F.width) | {r + s for r in (*F.regs, *F.mems) for s in (qs, ds)}
    refs = lambda ts: {t for x in ts if isinstance(x, str) for t in _WORD.findall(x) if t in known}
    comb = {n for n in F.assigns if n not in F.regs and n not in F.mems}

    def rewrite(x, t=None):
        """expression `x` with constants baked in; `t`: type it is assigned to"""
        e = D.simplify(x) if isinstance(x, str) else None
        return x if e is None else show(e if t is None else _store(e, t))

    def visit(n):
        deps, al, t = F.deps.get(n, ()), F.assigns[n], _type_of_width(F.width.get(n, 32))
        if (deps and not any(d in D.consts for d in deps)
                and not any(_ZERO_R.search(a[3]) or _ZERO_L.search(a[3]) for a in al)): return
        if len(al) == 1 and al[0][0] is None and al[0][1] is None:
            e = D.simplify(al[0][3])
            if e is None: return
            if e.kind == 'const' and isinstance(e.type, int) == isinstance(t, int):
                D.consts[n] = Node('const', t, val=_wrap(e.val, t), text=n if isinstance(t, int) else None)
            F.assigns[n] = [(None, None, al[0][2], show(_store(e, t)))]
        else:
            F.assigns[n] = [(rewrite(i), rewrite(l), w, rewrite(r, t if l is None else None)) for i, l, w, r in al]
        F.deps[n] = refs(x for a in F.assigns[n] for x in a) - {n}

    # producers first; a combinational loop is cut where it closes
    seen = set()
    for root in list(comb):
        stack = [(root, False)]
        while stack:
            n, ready = stack.pop()
            if ready: visit(n); continue
            if n in seen: continue
            seen.add(n); stack.append((n, True))
            stack += [(d, False) for d in F.deps.get(n, ()) if d in comb and d not in seen]

    for r, sq in list(F.regseq.items()):
        if not any(d in D.consts for d in F.regdeps.get(r, ())): continue
        new, t = [], _type_of_width(F.mems[r][0] if r in F.mems else F.regs[r])
        for i, l, w, x, guard in sq:
            g = D.simplify(guard) if guard else None
            if g is not None and g.kind == 'const':
                if not g.val: continue                    # never written
                guard = None
            elif g is not None:
                while g.kind == 'soft': g = g.args[0]     # prints as its argument
                guard = show(g)
                # emit() adds the parentheses; clang can reject `if ((a == b))`
                if g.op == '==': guard = guard[1:-1]
            new.append((rewrite(i), rewrite(l), w, rewrite(x, t if l is None else None), guard))
        F.regseq[r] = new
        F.regdeps[r] = refs(x for a in new for x in a) | {r + qs}
    tops = {n for n, _ in F.top_out}
    return sum(not isinstance(c.type, int) and n not in tops for n, c in D.consts.items())

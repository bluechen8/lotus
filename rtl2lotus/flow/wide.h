// Multi-word values for the generated Lotus tasks.  A Verilog signal wider than
// 64 bits becomes W<N>: N little-endian 32-bit words.  Every operation trims
// back to the declared bit width, so the C++ value is always the Verilog value.
//
// N is std::size_t, not int: std::array's extent is size_t, so an `int N`
// parameter would sit in a non-deduced context and every call would fail.
#pragma once
#include <cstdint>
#include <cstddef>
#include <array>
#include <type_traits>

// A header that defines WIDE_INLINE first (every LEVELPACK emit does) gets these
// helpers inlined into its tasks.  Plain `inline` is only a hint: clang, which
// builds the program, keeps many of them as calls, so reading one bit of a wide
// value costs ~60 instructions instead of ~3.  lotus_exec compiles tasks on their
// own to weigh them, and there the helpers do get inlined, so tasks with calls run
// far longer than the weight they were placed by.  The LEVELPACK=0 baseline leaves
// it off, as the paper did.
#ifdef WIDE_INLINE
#define WIDE_FN [[gnu::always_inline]] inline
#else
#define WIDE_FN inline
#endif

/// sign-extend a `bits`-wide Verilog value held in an unsigned C type
template <class S, class U> WIDE_FN S vsext(U v, unsigned bits) {
    unsigned sh = sizeof(S) * 8 - bits;
    if (!sh) return (S)v;
    using UU = typename std::make_unsigned<S>::type;
    return (S)((S)((UU)v << sh) >> sh);
}
template <std::size_t N> using W = std::array<uint32_t, N>;

template <std::size_t N> WIDE_FN W<N> wtrim(W<N> a, unsigned bits) {
    for (std::size_t i = 0; i < N; ++i) {
        unsigned lo = (unsigned)i * 32;
        if (lo >= bits) a[i] = 0;
        else if (bits - lo < 32) a[i] &= (uint32_t)((1ull << (bits - lo)) - 1);
    }
    return a;
}
template <std::size_t N> WIDE_FN W<N> wnot(W<N> a, unsigned bits) {
    for (std::size_t i = 0; i < N; ++i) a[i] = ~a[i];
    return wtrim(a, bits);
}
#define WBIN(name, op) \
    template <std::size_t N> WIDE_FN W<N> name(W<N> a, const W<N>& b) { \
        for (std::size_t i = 0; i < N; ++i) a[i] = a[i] op b[i]; return a; }
WBIN(wand, &) WBIN(wor, |) WBIN(wxor, ^)
#undef WBIN

template <std::size_t N> WIDE_FN W<N> wadd(const W<N>& a, const W<N>& b, unsigned bits) {
    W<N> r{}; uint64_t c = 0;
    for (std::size_t i = 0; i < N; ++i) {
        uint64_t s = (uint64_t)a[i] + b[i] + c; r[i] = (uint32_t)s; c = s >> 32;
    }
    return wtrim(r, bits);
}
template <std::size_t N> WIDE_FN W<N> wsub(const W<N>& a, const W<N>& b, unsigned bits) {
    W<N> r{}; uint64_t brw = 0;
    for (std::size_t i = 0; i < N; ++i) {
        uint64_t s = (uint64_t)a[i] - b[i] - brw; r[i] = (uint32_t)s; brw = (s >> 32) & 1;
    }
    return wtrim(r, bits);
}
template <std::size_t N> WIDE_FN W<N> wmul(const W<N>& a, const W<N>& b, unsigned bits) {
    W<N> r{};
    for (std::size_t i = 0; i < N; ++i) {
        uint64_t carry = 0;
        for (std::size_t j = 0; i + j < N; ++j) {
            uint64_t cur = (uint64_t)r[i + j] + (uint64_t)a[i] * b[j] + carry;
            r[i + j] = (uint32_t)cur; carry = cur >> 32;
        }
    }
    return wtrim(r, bits);
}
template <std::size_t N> WIDE_FN W<N> wshl(const W<N>& a, unsigned k, unsigned bits) {
    W<N> r{}; std::size_t ws = k / 32; unsigned bs = k % 32;
    for (std::size_t i = N; i-- > 0; ) {
        uint32_t v = 0;
        if (i >= ws) {
            v = a[i - ws] << bs;
            if (bs && i > ws) v |= (uint32_t)(a[i - ws - 1] >> (32 - bs));
        }
        r[i] = v;
    }
    return wtrim(r, bits);
}
template <std::size_t N> WIDE_FN W<N> wshr(const W<N>& a, unsigned k) {
    W<N> r{}; std::size_t ws = k / 32; unsigned bs = k % 32;
    for (std::size_t i = 0; i < N; ++i) {
        uint32_t v = 0;
        if (i + ws < N) {
            v = a[i + ws] >> bs;
            if (bs && i + ws + 1 < N) v |= (uint32_t)(a[i + ws + 1] << (32 - bs));
        }
        r[i] = v;
    }
    return r;
}
template <std::size_t N> WIDE_FN bool weq(const W<N>& a, const W<N>& b) {
    for (std::size_t i = 0; i < N; ++i) if (a[i] != b[i]) return false;
    return true;
}
template <std::size_t N> WIDE_FN bool wlt(const W<N>& a, const W<N>& b) {
    for (std::size_t i = N; i-- > 0; ) if (a[i] != b[i]) return a[i] < b[i];
    return false;
}
template <std::size_t N> WIDE_FN bool wlts(const W<N>& a, const W<N>& b, unsigned bits) {
    unsigned top = (bits - 1) % 32; std::size_t ti = (bits - 1) / 32;
    bool sa = (a[ti] >> top) & 1, sb = (b[ti] >> top) & 1;
    if (sa != sb) return sa;                       // negative < positive
    return wlt(a, b);
}
template <std::size_t N> WIDE_FN bool wredor(const W<N>& a) {
    for (std::size_t i = 0; i < N; ++i) if (a[i]) return true;
    return false;
}
template <std::size_t N> WIDE_FN bool wredand(const W<N>& a, unsigned bits) {
    return weq(a, wnot(W<N>{}, bits));
}
template <std::size_t N> WIDE_FN W<N> wfromu(uint64_t v) {
    W<N> r{}; r[0] = (uint32_t)v; if (N > 1) r[1] = (uint32_t)(v >> 32); return r;
}
template <std::size_t N, std::size_t M> WIDE_FN W<N> wresize(const W<M>& a) {
    W<N> r{}; for (std::size_t i = 0; i < N && i < M; ++i) r[i] = a[i]; return r;
}
template <std::size_t M> WIDE_FN uint64_t wlow(const W<M>& a) {
    return (uint64_t)a[0] | (M > 1 ? ((uint64_t)a[1] << 32) : 0ull);
}
/// NOTE(claude): a dynamic shift amount or bit index, narrowed to a uint32_t.
/// Radiance's gemmini shifts by operands that are themselves wider than 64
/// bits, and every consumer of an amount -- wshl/wshr/wshrs/wsel64, vshl/vshr,
/// and the bit-slicer's word/bit decomposition -- takes an `unsigned`.  The
/// narrowing is EXACT because it SATURATES: a Verilog shift is 0 (or the sign
/// fill) once the amount reaches the operand width, so any amount that does
/// not fit in 31 bits behaves exactly like 0x7fffffff -- which is still far
/// larger than the widest signal here.  0x7fffffff, not 0xffffffff: the
/// slicer's round-mask form reads the amount as an int32_t, and 0xffffffff
/// would arrive there as -1.
template <std::size_t N> WIDE_FN uint32_t wamt(const W<N>& a) {
    uint32_t hi = 0;
    for (std::size_t i = 1; i < N; ++i) hi |= a[i];
    return (hi || a[0] > 0x7fffffffu) ? 0x7fffffffu : a[0];
}

/// bits [lsb +: w] of a wide value, w <= 64.
/// No __uint128_t here: the Lotus cores are RV32 and do not have one.
template <std::size_t M> WIDE_FN uint64_t wsel64(const W<M>& a, unsigned lsb, unsigned w) {
    std::size_t ws = lsb / 32; unsigned bs = lsb % 32;
    uint64_t w0 = (ws     < M) ? a[ws]     : 0u;
    uint64_t w1 = (ws + 1 < M) ? a[ws + 1] : 0u;
    uint64_t w2 = (ws + 2 < M) ? a[ws + 2] : 0u;
    uint64_t v = bs ? ((w0 >> bs) | (w1 << (32 - bs)) | (w2 << (64 - bs)))
                    : (w0 | (w1 << 32));
    return w >= 64 ? v : (v & ((1ull << w) - 1));
}

// Verilog shifts saturate to 0 (or to the sign bit) once the amount reaches the
// operand width; the C++ shift operators are undefined there, and Rocket does
// shift by run-time amounts that reach it.
template <class T> WIDE_FN T vshl(T a, unsigned k) {
    return k >= sizeof(T) * 8 ? (T)0 : (T)(a << k);
}
template <class T> WIDE_FN T vshr(T a, unsigned k) {
    return k >= sizeof(T) * 8 ? (T)0 : (T)(a >> k);
}
/// Verilog `>>>` on a `bits`-wide signed value held in an unsigned C type.
/// The sign bit is bit `bits-1`, NOT the top bit of the C type.
template <class S, class U> WIDE_FN U vshrs(U a, unsigned k, unsigned bits) {
    S s = vsext<S>(a, bits);
    S r = (k >= sizeof(S) * 8) ? (S)(s < 0 ? -1 : 0) : (S)(s >> k);
    using UU = typename std::make_unsigned<S>::type;
    UU u = (UU)r;
    if (bits < sizeof(S) * 8) u &= (UU)(((UU)1 << bits) - 1);
    return (U)u;
}
/// sign-extend a `bits`-wide wide value up to `tobits`
template <std::size_t N, std::size_t M>
WIDE_FN W<N> wsextend(const W<M>& a, unsigned bits, unsigned tobits) {
    W<N> r = wresize<N>(a);
    if ((a[(bits - 1) / 32] >> ((bits - 1) % 32)) & 1) {
        W<N> hi = wnot(W<N>{}, tobits);            // ones in [0, tobits)
        W<N> lo = wnot(W<N>{}, bits);              // ones in [0, bits)
        r = wor(r, wand(hi, wnot(lo, tobits)));    // ones in [bits, tobits)
    }
    return wtrim(r, tobits);
}
/// sign-extend a narrow `bits`-wide value into an N-word value
template <std::size_t N>
WIDE_FN W<N> wfroms(uint64_t v, unsigned bits, unsigned tobits) {
    return wsextend<N, N>(wfromu<N>(v), bits, tobits);
}

/// arithmetic right shift of a wide value declared `bits` wide
template <std::size_t N> WIDE_FN W<N> wshrs(const W<N>& a, unsigned k, unsigned bits) {
    W<N> r = wshr(a, k);
    if ((a[(bits - 1) / 32] >> ((bits - 1) % 32)) & 1) {   // negative: fill ones
        W<N> ones = wnot(W<N>{}, bits);
        r = wtrim(wor(r, wnot(wshr(ones, k), bits)), bits);
    }
    return r;
}

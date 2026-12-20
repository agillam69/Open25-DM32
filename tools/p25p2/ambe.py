# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""AMBE+2 3600x2450 voice frames on the PC: the 72-bit air frame's FEC (as core/dmr/ambe/ambeFec.c), then speech
through mbelib (ISC licence, built as p2mbe.dll / libp2mbe.so by .github/workflows/p25p2-mbe.yml; see tools/p25p2/mbe).

Air frame (P25 Phase 2 and DMR alike): code words written in order as S0..S71 (C0 24 bits, C1 23, C2 11, C3 14, each
most significant bit first) and read four ways: air bit 4k = S(k), 4k+1 = S(18+k), 4k+2 = S(36+k), 4k+3 = S(54+k).
C0 is Golay(24,12); C1 is Golay(23,12) whitened by a sequence seeded from C0's data; C2, C3 are unprotected.
The 49 parameter bits: C0's 12 data bits, C1's 12, C2, C3, each most significant first (mbelib's ambe_d order).

Patent notice (mbelib's README): AMBE+2 may be covered by patents; check before use.
"""
import ctypes
import sys
from pathlib import Path

GOLAY_POLY = 0xC75  # x^11 + x^10 + x^6 + x^5 + x^4 + x^2 + 1


def golay23_encode(data):
    r = data << 11
    for i in range(22, 10, -1):
        if r >> i & 1:
            r ^= GOLAY_POLY << (i - 11)
    return data << 11 | r


def golay24_encode(data):
    cw = golay23_encode(data)
    return cw << 1 | (bin(cw).count("1") & 1)


# Syndrome -> error pattern, every pattern of up to three errors (the code is perfect: all 2048 syndromes)
_SYN = {}
for _w in range(4):
    from itertools import combinations
    for _bits in combinations(range(23), _w):
        _e = 0
        for _b in _bits:
            _e |= 1 << _b
        _r = _e
        for _i in range(22, 10, -1):
            if _r >> _i & 1:
                _r ^= GOLAY_POLY << (_i - 11)
        _SYN.setdefault(_r, _e)


def _syndrome(cw):
    r = cw
    for i in range(22, 10, -1):
        if r >> i & 1:
            r ^= GOLAY_POLY << (i - 11)
    return r & 0x7FF


def golay23_decode(cw):
    """-> (data, errors corrected)"""
    e = _SYN[_syndrome(cw)]
    return (cw ^ e) >> 11, bin(e).count("1")


def golay24_decode(cw):
    """-> (data, errors, failed): failed when four errors are seen (corrected 3 plus a wrong overall parity)"""
    data, n = golay23_decode(cw >> 1)
    fixed = golay23_encode(data) << 1 | (cw & 1)
    failed = n == 3 and (bin(fixed).count("1") & 1) != 0
    return data, n + (1 if (bin(fixed).count("1") & 1) else 0), failed


def c1_mask(c0_data):
    x = 16 * c0_data
    m = 0
    for _ in range(23):
        x = (173 * x + 13849) % 65536
        m = m << 1 | (x >> 15 & 1)
    return m


_LEN = (24, 23, 11, 14)


def deinterleave(frame):
    """9 bytes -> [C0, C1, C2, C3] as sent (C1 still whitened)"""
    air = [(frame[i >> 3] >> (7 - (i & 7))) & 1 for i in range(72)]
    s = [0] * 72
    for k in range(18):
        for j in range(4):
            s[18 * j + k] = air[4 * k + j]
    out, at = [], 0
    for n in _LEN:
        v = 0
        for b in s[at:at + n]:
            v = v << 1 | b
        out.append(v)
        at += n
    return out


def interleave(c):
    s = []
    for v, n in zip(c, _LEN):
        s += [(v >> (n - 1 - i)) & 1 for i in range(n)]
    air = [0] * 72
    for k in range(18):
        for j in range(4):
            air[4 * k + j] = s[18 * j + k]
    return bytes(int("".join(map(str, air[i:i + 8])), 2) for i in range(0, 72, 8))


def fec_decode(frame):
    """9-byte air frame -> (49 parameter bits as a list, errors corrected, C0 failed)"""
    c0, c1, c2, c3 = deinterleave(frame)
    d0, e0, bad = golay24_decode(c0)
    d1, e1 = golay23_decode(c1 ^ c1_mask(d0))
    bits = [(d0 >> (11 - i)) & 1 for i in range(12)] + [(d1 >> (11 - i)) & 1 for i in range(12)]
    bits += [(c2 >> (10 - i)) & 1 for i in range(11)] + [(c3 >> (13 - i)) & 1 for i in range(14)]
    return bits, e0 + e1, bad


def fec_encode(bits):
    v = [int("".join(map(str, bits[a:b])), 2) for a, b in ((0, 12), (12, 24), (24, 35), (35, 49))]
    return interleave([golay24_encode(v[0]), golay23_encode(v[1]) ^ c1_mask(v[0]), v[2], v[3]])


class Vocoder:
    """mbelib through tools/p25p2/mbe's shim: 49 bits -> 160 samples of 8 kHz speech"""

    def __init__(self, path=None):
        names = ["p2mbe.dll"] if sys.platform == "win32" else ["libp2mbe.so"]
        cands = [Path(path)] if path else [Path(__file__).resolve().parent / n for n in names]
        for p in cands:
            if p.is_file():
                self.lib = ctypes.CDLL(str(p))
                break
        else:
            raise FileNotFoundError("the AMBE+2 decoder library is missing: " + ", ".join(map(str, cands)) +
                                    " (build it with tools/p25p2/mbe, or take the p25p2-mbe workflow's artifact)")
        self.lib.p2mbe_decode.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.c_int]
        self.lib.p2mbe_decode.restype = ctypes.c_int
        self.reset()

    def reset(self):
        self.lib.p2mbe_reset()

    def decode(self, bits, errs=0, uvquality=3):
        pcm = (ctypes.c_short * 160)()
        self.lib.p2mbe_decode(bytes(bits), pcm, errs, uvquality)
        return list(pcm)

    def frame(self, frame72):
        """a 9-byte air frame -> 160 samples (and the FEC's corrections, C0 failed)"""
        bits, errs, bad = fec_decode(frame72)
        return self.decode(bits, 7 if bad else errs), errs, bad

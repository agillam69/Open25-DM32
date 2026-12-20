# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
# Reference model for docs/p25-phase2.md (numpy). Run from this folder on a mono 16-bit WAV of discriminator audio:
#   python p2model.py capture.wav            decode slots (ISCH, DUID, LCCH/FACCH/SACCH) at the file's rate
#   python p2demod8k.py capture.wav [snr_db] [lowpass_hz]   the 8 kHz tap demodulator against those bits
# t0 below is the first S-ISCH sample of the recording the note's table used; set it for another file.
# Phase 2 reference model: framing, ISCH, DUID, scrambler, RS(63,35), MAC CRCs, and an 8 kHz-tap demodulator.
# Independent implementation for Open25 (protocol facts from TIA-102.BBAC as used by public decoders).
import sys, wave
import numpy as np

# ---------------- codes ----------------
SYNC = 0x575D57F7FF
ISCH_C0 = 0x184229D461
ISCH_G = [0x343D8597, 0x58CBAA4E, 0x9DA3A171, 0x9048D9B72, 0x20807F7FF]
ISCH_G56 = 0x1C0F95C6D6  # bits 5 and 6 together (chn = 3); chn 1, 2 are not sent

def isch_cw(v):
    r = ISCH_C0
    for b in range(5):
        if v >> b & 1: r ^= ISCH_G[b]
    if (v >> 5) & 3 == 3: r ^= ISCH_G56
    return r

ISCH_VALID = list(range(16)) + list(range(105, 128))
ISCH_TAB = [(v, isch_cw(v)) for v in ISCH_VALID]

def isch_decode(cw):
    """-> (value, errs) ; value -2 for S-ISCH; -1 undecodable"""
    best = (-1, 99)
    for v, c in ISCH_TAB + [(-2, SYNC)]:
        d = bin(cw ^ c).count('1')
        if d < best[1]: best = (v, d)
    return best if best[1] <= 7 else (-1, best[1])

DUID_PAR = {8: 0xD, 4: 0xB, 2: 0xE, 1: 0x7}
def duid_cw(d):
    p = 0
    for b, v in DUID_PAR.items():
        if d & b: p ^= v
    return d << 4 | p
def duid_decode(cw):
    best = min(range(16), key=lambda d: bin(cw ^ duid_cw(d)).count('1'))
    e = bin(cw ^ duid_cw(best)).count('1')
    return (best, e) if e <= 1 else (-1, e)

def lfsr_bits(wacn, sysid, nac, n=4320):
    s = (wacn << 24) | (sysid << 12) | nac
    out = []
    for _ in range(n):
        out.append((s >> 43) & 1)
        b = ((s >> 33) ^ (s >> 19) ^ (s >> 14) ^ (s >> 8) ^ (s >> 3) ^ (s >> 43)) & 1
        s = ((s << 1) | b) & ((1 << 44) - 1)
    return out

# GF(64), x^6+x+1
EXP = [0] * 126; LOG = [0] * 64
x = 1
for i in range(63):
    EXP[i] = EXP[i + 63] = x; LOG[x] = i
    x <<= 1
    if x & 64: x ^= 0x43
def gmul(a, b): return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]
def ginv(a): return EXP[63 - LOG[a]]

def rs_decode(cw, erasures, r=28):
    """errors-and-erasures, roots a^1..a^r, cw[0] = highest degree. returns (cw, nfixed) or (None, -1)"""
    n = len(cw)
    S = []
    for j in range(1, r + 1):
        acc = 0
        for c in cw: acc = gmul(acc, EXP[j]) ^ c
        S.append(acc)
    if not any(S): return list(cw), 0
    # erasure locator
    lam = [1]
    for e in erasures:
        X = EXP[(n - 1 - e) % 63]
        lam = [a ^ gmul(X, b) for a, b in zip(lam + [0], [0] + lam)]
    # Berlekamp-Massey with erasures (Forney syndromes approach via modified BM)
    ne = len(erasures)
    C = lam[:]; B = lam[:]; L = ne; m = 1; b = 1
    for k in range(ne, r):
        d = S[k]
        for i in range(1, L + 1):
            if i < len(C): d ^= gmul(C[i], S[k - i])
        if d == 0: m += 1; continue
        T = C[:]
        coef = gmul(d, ginv(b))
        Bs = [0] * m + B
        C = C + [0] * max(0, len(Bs) - len(C))
        for i in range(len(Bs)): C[i] ^= gmul(coef, Bs[i])
        if 2 * L <= k + ne:
            L = k + 1 + ne - L; B = T; b = d; m = 1
        else:
            m += 1
    C = C[:L + 1]
    # Chien
    locs = []
    for i in range(n):
        Xinv = EXP[(63 - (n - 1 - i)) % 63]
        v = 0
        for c in reversed(C): v = gmul(v, Xinv) ^ c
        if v == 0: locs.append(i)
    if len(locs) != L: return None, -1
    # Forney: omega = S*C mod x^r
    om = [0] * r
    for i in range(r):
        for j in range(min(i + 1, len(C))): om[i] ^= gmul(C[j], S[i - j])
    dC = [C[i] if i % 2 == 1 else 0 for i in range(1, len(C))]
    out = list(cw)
    for i in locs:
        X = EXP[(n - 1 - i) % 63]; Xi = ginv(X)
        num = 0
        for c in reversed(om): num = gmul(num, Xi) ^ c
        den = 0
        for c in reversed(dC): den = gmul(den, Xi) ^ c
        if den == 0: return None, -1
        out[i] ^= gmul(num, ginv(den))  # fcr = 1: e = X^(1-fcr) * om/C' = om/C'
    for j in range(1, r + 1):
        acc = 0
        for c in out: acc = gmul(acc, EXP[j]) ^ c
        if acc: return None, -1
    return out, len(locs)

def crc12_ok(bits):
    reg = 0
    for b in bits:
        fb = ((reg >> 11) & 1) ^ b
        reg = (reg << 1) & 0xFFF
        if fb: reg ^= 0x897  # x^12+x^11+x^7+x^4+x^2+x+1 without x^12 -> 1000 1001 0111
    return reg == 0xFFF ^ 0  # checked below empirically

def crc_poly_rem(bits, poly, k):
    reg = 0
    for b in bits:
        fb = ((reg >> (k - 1)) & 1) ^ b
        reg = (reg << 1) & ((1 << k) - 1)
        if fb: reg ^= poly
    return reg

# Burst field positions (slot dibit indexes; ISCH is 0..19)
DUID_POS = [20, 57, 142, 179]
VOICE_POS = [21, 58, 106, 143]  # 36 dibits each (4V); 2V uses the first two
SACCH_RUNS = [(21, 36), (58, 84), (143, 36)]           # 156 dibits = 312 bits
FACCH_RUNS = [(21, 36), (58, 31), (110, 32), (143, 36)]  # 135 dibits = 270 bits

def run_bits(d, runs):
    out = []
    for s, n in runs:
        for k in range(s, s + n): out += [(d[k] >> 1) & 1, d[k] & 1]
    return out

def acch(d, fast, lcch):
    bits = run_bits(d, FACCH_RUNS if fast else SACCH_RUNS)
    j0, ers = (9, list(range(54, 63))) if fast else (5, list(range(57, 63)))
    hb = [0] * 63
    for i in range(0, len(bits), 6):
        v = 0
        for b in bits[i:i + 6]: v = v << 1 | b
        hb[j0 + i // 6] = v
    cw, nfix = rs_decode(hb, ers)
    if cw is None: return None, 'rs'
    nb = 144 if fast else (180 if lcch else 168)
    nb_tot = nb if lcch else nb + 12
    out = []
    for h in cw[j0:j0 + (nb_tot + 5) // 6]: out += [(h >> (5 - i)) & 1 for i in range(6)]
    out = out[:nb_tot]
    if lcch:
        ok = crc_poly_rem(out, 0x1021, 16) == 0x1D0F or crc16_op(out) == 0
    else:
        ok = crc12_check(out, nb)
    return out, ('ok' if ok else 'crc')

def crc16_op(bits):
    poly = (1 << 12) + (1 << 5) + 1; crc = 0
    for b in bits:
        crc = ((crc << 1) | b) & 0x1FFFF
        if crc & 0x10000: crc = (crc & 0xFFFF) ^ poly
    return (crc ^ 0xFFFF) & 0xFFFF

def crc12_check(bits, n):
    poly = [1,1,0,0,0,1,0,0,1,0,1,1,1]
    buf = bits[:n] + [0] * 12
    for i in range(n):
        if buf[i]:
            for j in range(13): buf[i + j] ^= poly[j]
    crc = 0
    for i in range(12): crc = crc << 1 | buf[n + i]
    got = 0
    for b in bits[n:n + 12]: got = got << 1 | b
    return (crc ^ 0xFFF) == got

# ---------------- demodulators ----------------
LEV = {0: 1, 1: 3, 2: -1, 3: -3}
def dibits_of(v, n): return [(v >> (2 * (n - 1 - i))) & 3 for i in range(n)]
SYNC_LV = np.array([LEV[d] for d in dibits_of(SYNC, 20)], float)
def slice4(v): return 1 if v >= 2 else 0 if v >= 0 else 2 if v >= -2 else 3

def load(path):
    w = wave.open(path)
    return np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(float), w.getframerate()

def ref_symbols(x, fs, sr=6000):
    """the 96 kHz reference: integrate-and-dump, timing from the syncs"""
    n = int(round(fs / sr))
    c = np.cumsum(np.concatenate([[0], x - x.mean()]))
    y = (c[n:] - c[:-n]) / n
    return y, fs / sr

if __name__ == '__main__':
    x, fs = load(sys.argv[1])
    y, sps = ref_symbols(x, fs)
    # coarse: first sync, then slots of 180 symbols on that grid, re-centred on each sync
    idx = (np.arange(20) * sps).round().astype(int)
    best = None
    for t in range(0, int(sps * 1000)):
        v = y[t + idx]; v = v - v.mean()
        r = v @ (SYNC_LV - SYNC_LV.mean()) / (np.linalg.norm(v) * np.linalg.norm(SYNC_LV - SYNC_LV.mean()) + 1e-9)
        if best is None or r > best[1]: best = (t, r)
    t0 = best[0]
    gain = 3 / np.mean(np.abs(y[t0 + idx[SYNC_LV == 3]]))
    nslots = int((len(y) - t0) / sps / 180) - 1
    stats = {}
    for s in range(nslots):
        base = t0 + s * 180 * sps
        d = [slice4(gain * y[int(round(base + k * sps))]) for k in range(180)]
        cw = 0
        for k in range(20): cw = cw << 2 | d[k]
        iv, ie = isch_decode(cw)
        dcw = 0
        for p in DUID_POS: dcw = dcw << 2 | d[p]
        du, de = duid_decode(dcw)
        res = ''
        if du == 13:
            bits, res = acch(d, False, True)
        elif du in (12, 15, 3, 9):
            bits, res = acch(d, du in (15, 9), False)
        key = (du, res)
        stats[key] = stats.get(key, 0) + 1
        if s < 24:
            info = 'S-ISCH' if iv == -2 else f'I-ISCH v={iv} chn={iv>>5&3} loc={iv>>3&3} fr={iv>>2&1} cnt={iv&3}' if iv >= 0 else 'ISCH?'
            print(f'slot {s:3d} {info:40s} e={ie} duid={du} {res}')
    print(stats)

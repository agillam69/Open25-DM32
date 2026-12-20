# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
# Reference model for docs/p25-phase2.md (numpy). Run from this folder on a mono 16-bit WAV of discriminator audio:
#   python p2model.py capture.wav            decode slots (ISCH, DUID, LCCH/FACCH/SACCH) at the file's rate
#   python p2demod8k.py capture.wav [snr_db] [lowpass_hz]   the 8 kHz tap demodulator against those bits
# t0 below is the first S-ISCH sample of the recording the note's table used; set it for another file.
# The 8 kHz tap demodulator, as it will be written in C, checked against the capture's verified 96 kHz bits.
import sys
import numpy as np
exec(open('p2model.py').read().split("if __name__ == '__main__':")[0])

def butter_lp(x, fc, fs, order=4):
    y = x.astype(float)
    K = np.tan(np.pi * fc / fs)
    for k in range(order // 2):
        q = 1 / (2 * np.sin(np.pi * (2 * k + 1) / (2 * order)))
        n = 1 / (1 + K / q + K * K)
        b0, b1, b2 = K * K * n, 2 * K * K * n, K * K * n
        a1, a2 = 2 * (K * K - 1) * n, (1 - K / q + K * K) * n
        out = np.zeros_like(y); x1 = x2 = y1 = y2 = 0.0
        for i in range(len(y)):
            v = b0 * y[i] + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2, x1 = x1, y[i]; y2, y1 = y1, v; out[i] = v
        y = out
    return y

# x3 interpolator, 8 -> 24 kHz: windowed sinc, 3 phases x 8 taps
TAPS = 8
def interp_table():
    t = []
    for p in range(3):
        f = p / 3.0
        k = np.arange(TAPS) - (TAPS // 2 - 1) - f
        h = np.sinc(k * 0.9) * np.kaiser(TAPS, 4) ** 0  # gentle low-pass at 0.45 * 8 kHz
        h = np.sinc(k) * (0.54 + 0.46 * np.cos(np.pi * k / (TAPS / 2)))
        t.append(h / h.sum())
    return np.array(t)

def demod(s8, n_eq=7, mu=0.004):
    """8 kHz samples -> list of (symbol index, dibit) plus sync times; returns dibit stream aligned to syncs"""
    H = interp_table()
    # 24 kHz
    up = np.zeros(len(s8) * 3)
    for p in range(3):
        up[p::3] = np.convolve(s8, H[p][::-1], 'full')[TAPS // 2 - 1: TAPS // 2 - 1 + len(s8)]
    # integrate and dump over one symbol (4 samples)
    c = np.cumsum(np.concatenate([[0], up]))
    y = (c[4:] - c[:-4]) / 4
    # remove DC with a slow average
    # sync correlation at every 24 kHz sample (symbol spacing 4)
    L = len(y) - 80
    s = SYNC_LV - SYNC_LV.mean()
    M = np.stack([y[i * 4: i * 4 + L] for i in range(20)], 1)
    Mc = M - M.mean(1, keepdims=True)
    r = (Mc @ s) / (np.linalg.norm(Mc, axis=1) * np.linalg.norm(s) + 1e-9)
    return y, r

if __name__ == '__main__':
    x, fs = load(sys.argv[1])
    x = x - x.mean()
    # emulate the tap: 3 kHz 4th-order low-pass, 8 kHz, plus optional noise
    snr_db = float(sys.argv[2]) if len(sys.argv) > 2 else 99
    lpf = float(sys.argv[3]) if len(sys.argv) > 3 else 3000
    xf = butter_lp(x, lpf, fs, 4)
    s8 = xf[::12].copy()
    if snr_db < 90:
        s8 += np.random.default_rng(0).standard_normal(len(s8)) * np.std(s8) / 10 ** (snr_db / 20)
    y, r = demod(s8)
    first = int(np.argmax(r[:24000 * 1]))
    # reference bits: 96 kHz model
    yr, sps = ref_symbols(x, fs)
    idx = (np.arange(20) * sps).round().astype(int)
    t0 = 6689
    gain = 3 / np.mean(np.abs(yr[t0 + idx[SYNC_LV == 3]]))
    nsl = int((len(yr) - t0) / sps / 180) - 1
    ref = []
    for sl in range(nsl):
        base = t0 + sl * 180 * sps
        ref += [slice4(gain * yr[int(round(base + k * sps))]) for k in range(180)]
    ref = np.array(ref)
    k0 = int(round((first * 4 - t0) / sps)); k0 -= k0 % 180
    ref = ref[k0:]
    print('ref offset syms', k0)
    print('first sync 24k idx', first, 'r', r[first], ' expected ~', t0 / 4)
    reflv = np.array([LEV[d] for d in ref], float)
    # equaliser: T/2 taps around each symbol centre, trained on all syncs then decision directed
    NT = 9  # taps at offsets -8..8 step 2 (24 kHz samples)
    offs = np.arange(-(NT // 2), NT // 2 + 1) * 2
    w = np.zeros(NT + 1); w[NT // 2] = 1.0
    # scale: first sync's level
    g = 3 / np.mean(np.abs(y[first + 4 * np.arange(20)][SYNC_LV == 3]))
    y = y * g
    mu = 0.002
    raw = np.array([slice4(y[first + 4 * k]) for k in range(min(len(ref), (len(y) - first - 40) // 4))])
    print('no-EQ SER', np.mean(raw != ref[:len(raw)]))
    out = []
    pos = first  # 24 kHz index of symbol 0 (the first sync's first symbol)
    nsym = min(len(ref), (len(y) - pos - 40) // 4)
    sync_pos = set()
    for k in range(nsym):
        p = pos + 4 * k
        v = np.concatenate([y[p + offs], [1.0]])
        z = w @ v
        in_sync = (k % 180) < 20 and reflv[k - k % 180: k - k % 180 + 20].tolist() == SYNC_LV.tolist()
        d = SYNC_LV[k % 180] if in_sync else max(-3, min(3, 2 * round((z - 1) / 2) + 1)) if z > -4 else -3
        e = d - z
        w += mu * e * v
        out.append(slice4(z))
    out = np.array(out)
    n = len(out)
    ser = np.mean(out != ref[:n])
    print(f'snr {snr_db} lpf {lpf}: symbols {n}  SER {ser:.5f}  (first 2000 {np.mean(out[:2000] != ref[:2000]):.4f}, rest {np.mean(out[2000:] != ref[2000:n]):.5f})')
    # count LCCH CRC passes on the 8k decision stream
    okc = tot = 0
    for sl in range(n // 180):
        dd = list(out[sl * 180:(sl + 1) * 180])
        dcw = 0
        for pp in DUID_POS: dcw = dcw << 2 | dd[pp]
        du, _ = duid_decode(dcw)
        if du == 13:
            tot += 1
            _, rr = acch(dd, False, True)
            okc += rr == 'ok'
    print('LCCH ok', okc, 'of', tot)

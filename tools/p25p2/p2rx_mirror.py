# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
# Usage, from this folder: python p2rx_mirror.py capture.wav [snr_db] [ppm]
# A line-for-line Python mirror of overlay/core/p25/p25p2_rx.c (integer arithmetic, C division), run on the real
# capture through an emulated tap, to check the C algorithm on real air before the radio.
import sys
import numpy as np
exec(open('p2model.py').read().split("if __name__ == '__main__':")[0])
sys.path.insert(0, "."); from p2demod8k import butter_lp  # noqa: E402


def cdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


SPS, REACH, CENTER, LVL, ONE = 4, 8, 4, 1024, 16384
TAPS = 9
INTERP = [[-193, 817, -2617, 13382, 6378, -1792, 527, -118], [-118, 527, -1792, 6379, 13381, -2617, 817, -193]]
SYNCV = 0x575D57F7FF
SIGN = [1 if ((SYNCV >> (2 * (19 - k))) & 3) == 1 else -1 for k in range(20)]


TOPS = [0, 0x1C0F95C6D6, 0xA853F8D3FD, 0x0CC5B6DAB1]
def isch_decode(cw):  # the C decoder's: 4 word families x location 0-2
    best = (-1, 99)
    if bin(cw ^ SYNCV).count('1') <= 4:
        return (-2, bin(cw ^ SYNCV).count('1'))
    for v in range(32):
        if (v >> 3) == 3: continue
        w = ISCH_C0
        for b in range(5):
            if v >> b & 1: w ^= ISCH_G[b]
        for t in TOPS:
            d = bin(cw ^ w ^ t).count('1')
            if d < best[1]: best = (v, d)
    return best if best[1] <= 7 else (-1, best[1])


class Rx:
    def __init__(self, on_slot):
        self.on_slot = on_slot
        self.inb = [0] * 8
        self.box = [0] * 4; self.bi = 0; self.bsum = 0
        self.line = [0] * 128; self.ln = 0
        self.locked = False; self.hunt_q = 0; self.hunt_left = 0; self.hunt_at = 0
        self.st = dict(syncs=0, slots=0, lost=0, shifts=0, isch_bad=0, sf_known=0)

    def at(self, i): return self.line[i & 127]

    def sync_q(self, i):
        corr = s = sq = 0
        for k in range(20):
            y = self.at(i - SPS * (19 - k)); corr += SIGN[k] * y; s += y; sq += y * y
        e = sq - cdiv(s * s, 20)
        if corr <= 0 or e <= 0 or corr * corr * 100 < 72 * 20 * e:
            return 0, corr, cdiv(s, 20)
        return cdiv(corr * corr * 65536, 20 * e + 1), corr, cdiv(s, 20)

    def lock(self):
        _, corr, mean = self.sync_q(self.hunt_at)
        outer = cdiv(corr, 20)
        if outer < 8: return
        self.gain = cdiv((3 * LVL) << 16, outer)
        self.w = [0] * (TAPS + 1); self.w[CENTER] = ONE
        self.w[TAPS] = -((mean * self.gain) >> 16) * (ONE // LVL)
        self.next = self.hunt_at - SPS * 19; self.frac = 0; self.rate = 0
        self.sym = 0; self.train = True; self.pos = None
        self.prev_ok = self.prev_sync = self.pp_ok = self.pp_sync = False
        self.miss = 0; self.locked = True; self.st['syncs'] += 1; self.dib = [0] * 180

    def hunt(self):
        i = self.ln - 1
        if self.ln < SPS * 20 + REACH: return
        q = self.sync_q(i)[0]
        if self.hunt_left:
            if q > self.hunt_q: self.hunt_q, self.hunt_at = q, i
            self.hunt_left -= 1
            if self.hunt_left == 0:
                self.hunt_q = 0; self.lock()
        elif q > 0:
            self.hunt_q, self.hunt_at, self.hunt_left = q, i, 4

    def isch_in(self):
        cw = 0
        for k in range(20): cw = cw << 2 | self.dib[k]
        v, e = isch_decode(cw)
        self.pp_ok, self.pp_sync = self.prev_ok, self.prev_sync
        pred = self.pos
        if v == -1:
            self.st['isch_bad'] += 1; self.miss += 1; self.prev_ok = False; return
        self.miss = 0
        sync = v == -2
        if sync:
            if pred is not None and (pred & 3) < 2: self.pos = None
        else:
            loc = (v >> 3) & 3
            if self.prev_ok: self.pos = loc * 4 + (0 if self.prev_sync else 1)
            elif pred is not None and (pred & 3) < 2 and pred // 4 == loc: self.pos = pred
            else: self.pos = None
        self.prev_ok = True; self.prev_sync = sync

    def timing(self):
        end = self.next - SPS
        c = [sum(SIGN[k] * self.at(end + d - 2 - SPS * (19 - k)) for k in range(20)) for d in range(5)]
        best = max(range(5), key=lambda d: (c[d], -d))
        best = 0
        for d in range(1, 5):
            if c[d] > c[best]: best = d
        if c[best] <= 0: return
        peak = (best - 2) * 256
        if 0 < best < 4:
            den = c[best - 1] - 2 * c[best] + c[best + 1]
            if den < 0:
                f = cdiv(128 * (c[best - 1] - c[best + 1]), den)
                peak += max(-128, min(128, f))
        err = peak - self.frac
        self.rate = max(-128, min(128, self.rate + cdiv(err, 32)))
        self.frac += cdiv(err, 4) + self.rate
        while self.frac >= 256: self.next += 1; self.frac -= 256; self.st['shifts'] += 1
        while self.frac < 0: self.next -= 1; self.frac += 256; self.st['shifts'] += 1

    def symbol(self):
        y = []
        acc = self.w[TAPS] * LVL
        for j in range(TAPS):
            i = self.next + 2 * j - 2 * CENTER
            v = (self.at(i) * (256 - self.frac) + self.at(i + 1) * self.frac) >> 8
            yy = (v * self.gain) >> 16
            yy = max(-16 * LVL, min(16 * LVL, yy))
            y.append(yy); acc += self.w[j] * yy
        z = acc >> 14
        known = self.train and self.sym < 20
        if known: d = 3 * LVL * SIGN[self.sym]
        else: d = 3 * LVL if z >= 2 * LVL else LVL if z >= 0 else -LVL if z >= -2 * LVL else -3 * LVL
        e = max(-4 * LVL, min(4 * LVL, d - z))
        sh = 13 if known else 15
        for j in range(TAPS): self.w[j] += (e * y[j]) >> sh
        self.w[TAPS] += (e * LVL) >> sh
        self.dib[self.sym] = 1 if z >= 2 * LVL else 0 if z >= 0 else 2 if z >= -2 * LVL else 3
        self.next += SPS
        self.sym += 1
        if self.sym == 20:
            self.isch_in()
            if self.miss >= 8:
                self.locked = False; self.hunt_q = 0; self.hunt_left = 0; self.st['lost'] += 1; return
            if self.prev_ok and self.prev_sync: self.timing()
        if self.sym == 180:
            self.st['slots'] += 1
            if self.pos is not None: self.st['sf_known'] += 1
            self.on_slot(list(self.dib), self.pos)
            if self.pos is not None:
                self.pos = (self.pos + 1) % 12; self.train = (self.pos & 3) >= 2
            else:
                self.train = self.prev_ok and self.pp_ok and not self.pp_sync
            self.sym = 0

    def push24(self, v):
        v = max(-32768, min(32767, v))
        self.bsum += v - self.box[self.bi]; self.box[self.bi] = v; self.bi = (self.bi + 1) & 3
        self.line[self.ln & 127] = int(cdiv(self.bsum, 4)); self.ln += 1
        if not self.locked:
            self.hunt(); return
        while self.locked and self.ln - 1 - (self.next + REACH + 1) >= 0:
            self.symbol()

    def feed(self, s):
        for x in s:
            self.inb = self.inb[1:] + [int(x)]
            self.push24(self.inb[3])
            for p in range(2):
                self.push24(sum(INTERP[p][t] * self.inb[t] for t in range(8)) >> 14)


if __name__ == '__main__':
    x, fs = load(sys.argv[1])
    x = x - x.mean()
    snr = float(sys.argv[2]) if len(sys.argv) > 2 else 99
    ppm = float(sys.argv[3]) if len(sys.argv) > 3 else 0
    xf = butter_lp(x, 3000, fs, 4)
    step = 12 * (1 + ppm * 1e-6)
    t = np.arange(0, len(xf) - 2, step)
    s8 = np.interp(t, np.arange(len(xf)), xf)
    s8 = s8 / np.std(s8) * 3000
    if snr < 90:
        s8 = s8 + np.random.default_rng(1).standard_normal(len(s8)) * 3000 / 10 ** (snr / 20)
    s8 = np.clip(np.round(s8), -32768, 32767)
    res = {'lcch': 0, 'lcch_ok': 0, 'scr_ok': 0, 'scr': 0}
    mask = lfsr_bits(0x92715, 0x1F8, 0x02C, 4320)

    def on_slot(d, pos):
        dcw = 0
        for p in DUID_POS: dcw = dcw << 2 | d[p]
        du, _ = duid_decode(dcw)
        if du == 13:
            res['lcch'] += 1
            res['lcch_ok'] += acch(d, False, True)[1] == 'ok'
        elif du in (9, 3) and pos is not None:
            dd = list(d)
            for k in range(20, 180):
                if k in (20, 57, 142, 179): continue
                bi = pos * 360 + 2 * k - 20
                dd[k] ^= (mask[bi] << 1) | mask[bi + 1]
            res['scr'] += 1
            res['scr_ok'] += acch(dd, du == 9, False)[1] == 'ok'

    rx = Rx(on_slot)
    rx.feed(s8)
    print(f'snr {snr} ppm {ppm}: {rx.st}  LCCH ok {res["lcch_ok"]}/{res["lcch"]}  scrambled FACCH/SACCH ok {res["scr_ok"]}/{res["scr"]}')

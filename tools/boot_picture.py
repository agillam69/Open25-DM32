# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""The radio's boot picture (dev53, settings key 0x8101): a small image in three colors on the screen's background.

Value: version 1, width, height, 3 x RGB565 (LE), then the rows run-length coded: color << 6 | (run - 1), color 0 the
background, runs of 1-64 that never cross a row (as tools/w2wfp/logo_c.py). BOOT_MAX bytes at most: the second settings
block also holds the trunked systems' channels."""
import struct

import numpy as np

BOOT_MAX = 1400
SIZES = (140, 128, 112, 96, 80, 64, 48)


def encode(idx, colors):
    """idx: rows of color numbers 0-3; colors: 3 (r, g, b)"""
    h, w = idx.shape
    out = bytearray([1, w, h])
    for r, g, b in colors:
        out += struct.pack("<H", (int(r) & 0xF8) << 8 | (int(g) & 0xFC) << 3 | int(b) >> 3)
    for row in idx:
        x = 0
        while x < w:
            n = 1
            while x + n < w and row[x + n] == row[x] and n < 64:
                n += 1
            out.append(int(row[x]) << 6 | (n - 1))
            x += n
    return bytes(out)


def decode(b):
    """(idx, colors) of a value; ValueError when the radio would refuse it"""
    if len(b) < 10 or b[0] != 1 or not 8 <= b[1] <= 200 or not 8 <= b[2] <= 200:
        raise ValueError("not a boot picture")
    w, h = b[1], b[2]
    colors = []
    for i in range(3):
        v = struct.unpack_from("<H", b, 3 + 2 * i)[0]
        colors.append(((v >> 11) << 3, (v >> 5 & 63) << 2, (v & 31) << 3))
    idx = np.zeros((h, w), np.uint8)
    x = y = 0
    for c in b[9:]:
        n = (c & 63) + 1
        if y >= h or x + n > w:
            raise ValueError("a run past its row")
        idx[y, x:x + n] = c >> 6
        x += n
        if x == w:
            x, y = 0, y + 1
    if y != h or x:
        raise ValueError("rows missing")
    return idx, colors


def convert(rgba):
    """An h x w x 4 uint8 image -> the value: the largest size that fits BOOT_MAX. Transparent and near-black parts
    become the background; the rest goes to its three main colors"""
    ih, iw = rgba.shape[:2]
    for size in SIZES:
        s = size / max(ih, iw)
        w, h = max(8, round(iw * s)), max(8, round(ih * s))
        ys, xs = np.arange(h + 1) * ih // h, np.arange(w + 1) * iw // w
        small = np.array([[rgba[ys[j]:max(ys[j] + 1, ys[j + 1]), xs[i]:max(xs[i] + 1, xs[i + 1])].reshape(-1, 4).mean(0)
                           for i in range(w)] for j in range(h)])
        ink = (small[..., 3] >= 128) & (small[..., :3].max(-1) >= 48)
        px = small[..., :3][ink]
        if not len(px):
            raise ValueError("the picture is empty (all transparent or black)")
        cen = np.array([px[np.argsort(px.sum(1))[int(q * (len(px) - 1))]] for q in (0.05, 0.5, 0.95)])
        for _ in range(15):
            lab = ((px[:, None] - cen[None]) ** 2).sum(-1).argmin(1)
            cen = np.array([px[lab == k].mean(0) if (lab == k).any() else cen[k] for k in range(3)])
        idx = np.zeros((h, w), np.uint8)
        idx[ink] = lab + 1
        v = encode(idx, cen)
        if len(v) <= BOOT_MAX:
            return v
    raise ValueError("too detailed for the radio: use a simpler picture with flat colors")

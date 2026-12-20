#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Show and spread a codeplug image's settings area over its two 4 KB blocks (r15-trunk-dev5 firmware and later).

    python tools/rfkv_pack.py info  codeplug.bin
    python tools/rfkv_pack.py pack  codeplug.bin -o packed.bin

The settings area (EEPROM image 0xE000, docs/spec/codeplug-settings.md) holds the trunked systems, their sites and
control channels, and each channel's trunking tag, in 4 KB. The firmware also reads a second block (the
continuation, 0xF000) that the first one's header names.

pack moves every system entry (sites, control channels, plan rows: keys 0x0200-0x02FF) to the second block and keeps
everything else in the first: the system records and channel tags stay where a codeplug editor sees them, and the
first block gets the room for new ones. After adding a system in an editor, run pack again: the editor's new entries
are taken from the first block, joined to the ones already in the second, renumbered, and moved. Entries of systems
that no longer exist are dropped.

Write the result with the whole EEPROM image so the second block goes too:

    python cps_client.py --port COM17 --offset 0x700000 --regions codeplug write packed.bin

Firmware before dev5 reads only the first block: on it a packed codeplug's systems have no control channels.
"""
import argparse
import struct
import sys
import zlib

AREA, CONT, SECTOR, HDR = 0xE000, 0xF000, 0x1000, 16
ROOM = SECTOR - HDR
SYSTEMS, ENTRIES, SECRETS, TAGS = (0x0100, 0x01FF), (0x0200, 0x02FF), (0x0300, 0x03FF), (0x0400, 0x07FF)
FAMILIES = [((0x0001, 0x00FF), "radio settings"), (SYSTEMS, "systems"), (ENTRIES, "system entries (sites, control "
            "channels, plan rows)"), (SECRETS, "system secrets"), (TAGS, "channel tags"), ((0x0800, 0x7FFF), "other")]
TYPES = {1: "DMR Tier III", 2: "NXDN", 3: "P25", 4: "P25"}
CLASSES = {0: "channel", 1: "site", 2: "plan row"}


def parse(b):
    """[(key, value)] of a valid area, None if it isn't one, and its continuation offset"""
    b = bytes(b)
    if b[:4] != b"RFKV" or b[4] != 1:
        return None, 0
    hdr, n = b[5], struct.unpack_from("<H", b, 6)[0]
    if hdr < HDR or hdr + n > SECTOR or zlib.crc32(b[hdr:hdr + n]) != struct.unpack_from("<I", b, 8)[0]:
        return None, 0
    out, at = [], 0
    while at < n:
        if n - at < 4:
            return None, 0
        k, ln = struct.unpack_from("<HH", b, hdr + at)
        if ln > n - at - 4:
            return None, 0
        out.append((k, b[hdr + at + 4:hdr + at + 4 + ln]))
        at += 4 + ln
    return out, struct.unpack_from("<I", b, 12)[0]


def build(entries, cont_off):
    data = b"".join(struct.pack("<HH", k, len(v)) + v for k, v in entries)
    if len(data) > ROOM:
        raise SystemExit(f"error: {len(data)} bytes of entries do not fit a block's {ROOM}")
    head = b"RFKV" + bytes([1, HDR]) + struct.pack("<HII", len(data), zlib.crc32(data), cont_off)
    return head + data + b"\xff" * (ROOM - len(data))


def size(entries):
    return sum(4 + len(v) for _, v in entries)


def in_(k, r):
    return r[0] <= k <= r[1]


def read_image(path):
    img = bytearray(open(path, "rb").read())
    if len(img) < 0x10000:
        raise SystemExit(f"error: {path} is {len(img)} bytes: not a codeplug image (needs the EEPROM image 0x0-0x10000)")
    first, off = parse(img[AREA:AREA + SECTOR])
    if first is None:
        raise SystemExit(f"error: {path} has no valid settings area at 0xE000")
    cont = []
    if off == CONT:
        cont, _ = parse(img[CONT:CONT + SECTOR])
        if cont is None:
            raise SystemExit(f"error: the first block names a second block at 0xF000 that isn't valid")
    elif off not in (0,):
        print(f"note: the first block's bytes 12-15 hold {off:#x}, which names no second block; ignored")
    return img, first, cont


def as_radio(first, cont):
    """The keys as the firmware reads them: the first block's entry of a key wins, then the second block's"""
    seen, out = set(), []
    for k, v in first + cont:
        if k not in seen:
            seen.add(k)
            out.append((k, v))
    return out


def info(path):
    img, first, cont = read_image(path)
    keys = as_radio(first, cont)
    for name, block in (("first block (0xE000)", first), ("second block (0xF000)", cont)):
        used = HDR + size(block)
        print(f"{name}: {len(block)} keys, {used} of {SECTOR} bytes used, {SECTOR - used} free")
    print()
    for (lo, hi), label in FAMILIES:
        fam = [(k, v) for k, v in keys if lo <= k <= hi]
        if fam:
            print(f"  {lo:#06x}-{hi:#06x} {label}: {len(fam)} keys, {size(fam)} bytes")
    systems = {k - SYSTEMS[0]: v for k, v in keys if in_(k, SYSTEMS) and v and v[0] not in (0, 0xFF)}
    ents = [v for k, v in keys if in_(k, ENTRIES) and len(v) >= 4]
    print(f"\n{len(ents)} of 256 system entry keys used")
    for n, v in sorted(systems.items()):
        name = v[12:28].split(b"\xff")[0].split(b"\0")[0].decode("ascii", "replace") if len(v) >= 28 else "?"
        mine = [e for e in ents if e[0] == n]
        ctl = sum(1 for e in mine if e[1] == 0 and e[3] & 1)
        other = {CLASSES.get(c, f"class {c}"): sum(1 for e in mine if e[1] == c) for c in sorted({e[1] for e in mine})}
        warn = "  (over 64: the radio hunts the first 64)" if ctl > 64 else ""
        print(f"  system {n}: {TYPES.get(v[0], f'type {v[0]}')} '{name}', {ctl} control channels{warn}, "
              + "entries: " + ", ".join(f"{c} {cls}" for cls, c in other.items()))
    orphans = [e for e in ents if e[0] not in systems]
    if orphans:
        print(f"  {len(orphans)} entries name no system (pack drops them)")


def pack(path, out):
    img, first, cont = read_image(path)
    # Everything but the entries: as the radio reads it (the first block's wins)
    rest = [(k, v) for k, v in as_radio(first, cont) if not in_(k, ENTRIES)]
    systems = {k - SYSTEMS[0] for k, v in rest if in_(k, SYSTEMS) and v and v[0] not in (0, 0xFF)}
    # The entries: those already moved, then the first block's (an editor's new ones), every one counted, an exact
    # repeat once. Their key numbers carry no meaning beyond order (channel-modes.md 7.2), so they are renumbered
    ents, seen, dropped = [], set(), 0
    for k, v in [(k, v) for k, v in cont if in_(k, ENTRIES)] + [(k, v) for k, v in first if in_(k, ENTRIES)]:
        if len(v) < 4 or v in seen:
            continue
        seen.add(v)
        if v[0] not in systems:
            dropped += 1
            continue
        ents.append(v)
    ents.sort(key=lambda v: v[0])           # by system, each system's order kept (a stable sort)
    if len(ents) > ENTRIES[1] - ENTRIES[0] + 1:
        raise SystemExit(f"error: {len(ents)} system entries; the format has 256 keys for them")
    moved = [(ENTRIES[0] + i, v) for i, v in enumerate(ents)]
    if size(rest) > ROOM:
        raise SystemExit(f"error: the first block's keys need {size(rest)} bytes of {ROOM} even with every entry moved")
    if size(moved) > ROOM:
        raise SystemExit(f"error: the entries need {size(moved)} bytes; the second block holds {ROOM}")
    img[AREA:AREA + SECTOR] = build(rest, CONT)
    img[CONT:CONT + SECTOR] = build(moved, 0)
    # The radio's view of the result must be what was meant
    f2, o2 = parse(img[AREA:AREA + SECTOR])
    c2, _ = parse(img[CONT:CONT + SECTOR])
    assert o2 == CONT and as_radio(f2, c2) == rest + moved
    open(out, "wb").write(img)
    print(f"{out}: first block {HDR + size(rest)} bytes ({len(rest)} keys), second block {HDR + size(moved)} bytes "
          f"({len(moved)} system entries)" + (f"; {dropped} entries of deleted systems dropped" if dropped else ""))
    print(f"free: {ROOM - size(rest)} bytes in the first block, {ROOM - size(moved)} in the second")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("info", help="what the settings area holds and how full each block is")
    i.add_argument("image")
    p = sub.add_parser("pack", help="move the system entries to the second block")
    p.add_argument("image")
    p.add_argument("-o", "--out", required=True)
    a = ap.parse_args()
    if a.cmd == "info":
        info(a.image)
    else:
        pack(a.image, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

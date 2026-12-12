#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 The RadioFoundry Authors
"""Import/export POCSAG aliases over the existing fast codeplug interface."""
import argparse
import csv
import struct
import sys
import zlib

from cps_client import SECTOR, CpsError
from cps_fast import open_link, MODE_DIRECT, FastError

MAX_COUNT = 2000
BANK_SIZE = 0x12000
RECORD_SIZE = 35
BANK_MAGIC = b"PGA2"
PENDING_MAGIC = b"PGW2"
MAX_TEXT = 30
HEADER = ["RIC", "Agency", "Alias"]


def records_for(rows, limit=MAX_COUNT):
    if len(rows) > limit:
        raise ValueError(f"at most {limit} aliases")
    records = []
    seen = set()
    for ric, agency, alias in rows:
        ric = str(ric).strip()
        if not ric.isascii() or not ric.isdecimal() or int(ric) > 0x1FFFFF:
            raise ValueError(f"invalid RIC: {ric}")
        ric = int(ric)
        if ric in seen:
            raise ValueError(f"duplicate RIC: {ric}")
        seen.add(ric)
        a, b = agency.strip().encode("ascii"), alias.strip().encode("ascii")
        if not 1 <= len(a) + len(b) <= MAX_TEXT or any(c < 32 or c > 126 for c in a + b):
            raise ValueError(f"RIC {ric}: use 1–30 printable ASCII characters across Agency and Alias")
        records.append((ric, ric.to_bytes(3, "little") + bytes([len(a), len(b)]) + a + b))
    return [record for _, record in sorted(records)]


def encode_bank(rows, generation):
    if not 1 <= generation <= 0xFFFFFFFF:
        raise ValueError("alias generation exhausted")
    records = records_for(rows)
    body = b"".join(r.ljust(RECORD_SIZE, b"\0") for r in records)
    header = BANK_MAGIC + struct.pack("<IHH", generation, len(records), RECORD_SIZE)
    header += struct.pack("<I", zlib.crc32(body, zlib.crc32(header)))
    return (header + body).ljust(BANK_SIZE, b"\xff")


def decode_bank(data):
    if len(data) != BANK_SIZE or data[:4] != BANK_MAGIC:
        return None
    gen, count, size, crc = struct.unpack_from("<IHHI", data, 4)
    body = data[16:16 + count * RECORD_SIZE]
    if not gen or count > MAX_COUNT or size != RECORD_SIZE or zlib.crc32(body, zlib.crc32(data[:12])) != crc:
        return None
    rows, prev = [], -1
    for off in range(0, len(body), RECORD_SIZE):
        r = body[off:off + RECORD_SIZE]
        ric = int.from_bytes(r[:3], "little")
        a, b = r[3:5]
        n = a + b
        if not prev < ric <= 0x1FFFFF or not 1 <= n <= MAX_TEXT or any(r[5+n:]) or any(c < 32 or c > 126 for c in r[5:5+n]):
            return None
        rows.append((ric, r[5:5+a].decode("ascii"), r[5+a:5+n].decode("ascii")))
        prev = ric
    return gen, rows


def read_banks(link, addr):
    banks = []
    for base in (addr, addr + BANK_SIZE):
        banks.append(b"".join(link.read_block(base + i) for i in range(0, BANK_SIZE, SECTOR)))
    return banks


def active_bank(banks):
    valid = [(v[0], i, v[1]) for i, b in enumerate(banks) if (v := decode_bank(b)) is not None]
    return max(valid, default=(0, -1, []), key=lambda x: (x[0], -x[1]))


def inspect_banks(link, info):
    addr = info["pager_alias_addr"]
    print(f"Alias region: physical 0x{info['base'] + addr:06X}, "
          f"two banks of {BANK_SIZE // 1024} KiB")
    for i, bank in enumerate(read_banks(link, addr)):
        decoded = decode_bank(bank)
        used = [pos for pos in range(0, BANK_SIZE, SECTOR)
                if bank[pos:pos + SECTOR] != b"\xff" * SECTOR]
        state = ("valid" if decoded is not None else "blank" if not used else
                 "pending" if bank[:4] == PENDING_MAGIC else
                 "invalid alias bank" if bank[:4] == BANK_MAGIC else "unrecognized")
        print(f"Bank {i}: {state}; {len(used)}/{BANK_SIZE // SECTOR} nonblank sectors; "
              f"header={bank[:16].hex(' ')}; CRC32={zlib.crc32(bank):08x}")
        if decoded is not None:
            print(f"  Generation {decoded[0]}, {len(decoded[1])} aliases")
        if used:
            print("  Nonblank physical sectors: " + ", ".join(
                f"0x{info['base'] + addr + i * BANK_SIZE + pos:06X}" for pos in used))


def upload_bank(link, addr, rows):
    banks = read_banks(link, addr)
    for bank in banks:
        if bank[:4] not in (BANK_MAGIC, PENDING_MAGIC) and bank != b"\xff" * BANK_SIZE:
            raise ValueError("reserved alias flash contains unrecognized data; refusing to overwrite")
    generation, active, _ = active_bank(banks)
    target = 1 if active == 0 else 0
    base = addr + target * BANK_SIZE
    image = encode_bank(rows, generation + 1)
    pending = PENDING_MAGIC + image[4:SECTOR]
    link.begin(MODE_DIRECT)
    try:
        if any(link.read_block(addr + i * BANK_SIZE) != banks[i][:SECTOR] for i in range(2)):
            raise ValueError("alias bank changed during upload; retry")
        link.write_block(base, pending)
        for pos in range(SECTOR, BANK_SIZE, SECTOR):
            block = image[pos:pos + SECTOR]
            if block != banks[target][pos:pos + SECTOR]:
                link.write_block(base + pos, block)
        # Verify the whole candidate before publishing its header.
        for pos in range(0, BANK_SIZE, SECTOR):
            expected = pending if pos == 0 else image[pos:pos + SECTOR]
            if link.read_block(base + pos) != expected:
                raise ValueError("alias bank verification failed")
        link.write_block(base, image[:SECTOR])
        link.commit()
    except Exception:
        link.abort()
        raise
    if link.read_block(base) != image[:SECTOR]:
        raise ValueError("alias commit verification failed")
    return len(rows)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port")
    p.add_argument("--exec", dest="exec_cmd")
    sub = p.add_subparsers(dest="command", required=True)
    for cmd in ("import", "export"):
        sub.add_parser(cmd).add_argument("csv")
    sub.add_parser("inspect", help="read-only diagnostic of reserved alias flash")
    args = p.parse_args()
    try:
        rows_in = None
        if args.command == "import":
            with open(args.csv, newline="", encoding="utf-8-sig") as f:
                rd = csv.reader(f, strict=True)
                if next(rd, None) != HEADER:
                    raise ValueError("expected CSV header: RIC,Agency,Alias")
                rows_in = [r for r in rd if r]
                records_for(rows_in)
        link = open_link(args.port, args.exec_cmd)
        try:
            info = link.info()
            bank_addr = info.get("pager_alias_addr")
            if bank_addr is None or info.get("pager_alias_bank") != BANK_SIZE:
                raise ValueError("radio does not support dedicated pager alias banks; update firmware first")
            if args.command == "inspect":
                inspect_banks(link, info)
            elif rows_in is not None:
                if info["base"] + bank_addr == 0xFDC000:
                    raise ValueError("old pager alias layout overlaps the factory sentinel; update firmware first")
                print(f"Imported {upload_bank(link, bank_addr, rows_in)} aliases")
            else:
                _, _, rows = active_bank(read_banks(link, bank_addr))
                with open(args.csv, "w", newline="", encoding="utf-8") as f:
                    wr = csv.writer(f)
                    wr.writerow(HEADER)
                    wr.writerows((f"{ric:07d}", agency, alias) for ric, agency, alias in rows)
                print(f"Exported {len(rows)} aliases")
        finally:
            link.close()
    except (ValueError, OSError, csv.Error, FastError, CpsError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

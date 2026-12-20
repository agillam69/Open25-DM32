#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Import a ProScan export of a Uniden scanner's favorites (File > Export, the .csv with "Favorites / Systems") into a
DM-32UV codeplug image: receive-only channels in zones of their own.

    python tools/import_proscan.py EXPORT.csv CODEPLUG.bin --out NEW.bin [--prefix "WA "] [--dry-run]

What the DM-32 can take, it gets:
  - conventional channels the radio can receive (16-65, 136-740, 764-776, 794-870 MHz: the rated bands and the Classic
    build's receive past them) as analog FM, receive only, no tones (25 kHz where the export says FM, else 12.5 kHz).
    AM is left out: the air band, and 27 MHz CB unless the export says FM;
  - P25 trunked sites (the export's sites with a P25 NAC and no Motorola band plan) as listen-only P25 trunked systems,
    every site frequency a control channel candidate, with a Follow all channel.
Each favorites list becomes a zone named PREFIX + its name (80 channels a zone, more go on in "... 2"). Left out and
listed at the end: Motorola, DMR and other trunked systems the radio can't follow, and anything out of band.
Nothing is written to a radio: write NEW.bin with the codeplug editor (or cps_client) after looking at the report.
"""
import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpmodel as M  # noqa: E402

# The Classic build's receive range (boards/dm32/board.c with CONFIG_RX_EXT_ALWAYS): the rated bands and the receive
# past them (sensitivity there not guaranteed). No AM (CONFIG_AM_RX is off), no broadcast FM
BANDS = ((16e6, 65e6), (136e6, 740e6), (764e6, 776e6), (794e6, 870e6))
RATED = ((136e6, 174e6), (400e6, 480e6), (764e6, 776e6), (794e6, 870e6))


def in_band(hz):
    return any(lo <= hz <= hi for lo, hi in BANDS)


def parse(path):
    """[(favorite, [items])]: items ('conv', system, name, hz, mod) and ('site', site name, kind, [hz], has_bandplan)"""
    lines = open(path, encoding="utf-8-sig", errors="replace").read().splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("Favorites / Systems"))
    except StopIteration:
        raise SystemExit(f"{path}: no 'Favorites / Systems' section: not a ProScan favorites export")
    favs, hdr, system, site = [], "", "", None
    for line in lines[start + 1:]:
        if not line.strip():
            continue
        row = next(csv.reader([line]))
        if not line.startswith('"'):
            hdr = line
            continue
        h0 = hdr.split(",")[0]
        if h0 == "Favorite Name":
            favs.append((row[0].strip(), []))
            system, site = "", None
        elif h0 == "System Name":
            system, site = row[0].strip(), None
        elif h0 == "Channel Name" and ",Frequency," in hdr:
            try:
                hz = round(float(row[2]) * 1e6)
            except ValueError:
                continue
            favs[-1][1].append(("conv", system, row[0].strip(), hz, row[3].strip()))
        elif h0 == "Site Name":
            site = ["site", row[0].strip(), "P25" if "P25 NAC" in hdr else "other", [], False]
            favs[-1][1].append(site)
        elif h0.startswith("BP 0") and site is not None:
            site[4] = any(x.strip() not in ("", "0.000000") for x in row[0::2])
        elif h0 == "Frequency" and site is not None:
            try:
                site[3].append(round(float(row[0]) * 1e6))
            except ValueError:
                pass
    return favs


def short(text, n=16):
    return " ".join(text.split())[:n].strip()


def apply(cp, favs, prefix="", dry_run=False, am_ok=False, log=print):
    """The import into cp (a cpmodel.Codeplug); returns (made, skipped). am_ok: the radio receives the air band in AM
    (the private dev43rw build and later): air band channels are made there (the radio receives them in AM)"""
    skipped = []
    made = {"channels": 0, "zones": 0, "systems": 0, "trunked": 0}
    by_hz = {}              # frequency -> channel number made: a frequency in several lists is one channel in each zone
    systems = {}            # a P25 network's key -> (system number, its channel): sites of one network share a system
    max_new = M.SYSTEMS_RUN - len(cp.systems) if hasattr(M, "SYSTEMS_RUN") else 8 - len(cp.systems)
    for fav, items in favs:
        plan = []       # (kind, name, data)
        seen = set()
        for it in items:
            if it[0] == "conv":
                _, system, name, hz, mod = it
                label = name if name and not name.lower().startswith("channel ") else f"{system} {name}"
                air = 108e6 <= hz < 137e6
                am = mod.upper() == "AM" or air or (mod.upper() != "FM" and (26e6 <= hz < 28e6 or
                                                                            225e6 <= hz < 400e6))
                if am and not (am_ok and air):
                    skipped.append((fav, label, hz, "AM (air bands, 27 MHz CB): no AM receive in this build"))
                elif not (in_band(hz) or (am_ok and air)):
                    skipped.append((fav, label, hz, "outside the radio's bands"))
                elif hz in seen:
                    skipped.append((fav, label, hz, "same frequency already in this zone"))
                else:
                    seen.add(hz)
                    plan.append(("fm", short(label), (hz, mod.upper() == "FM")))
            else:
                _, sname, kind, freqs, bandplan = it
                ok = [hz for hz in freqs if in_band(hz)]
                if kind != "P25" or bandplan:
                    why = "Motorola (band plan): its 3600-baud control channel can't be followed" if bandplan else \
                        "a DMR / other trunked site: not followed by this radio"
                    skipped.append((fav, sname, freqs[0] if freqs else 0, why))
                elif not ok:
                    skipped.append((fav, sname, freqs[0] if freqs else 0, "P25 site outside the radio's bands"))
                else:
                    generic = sname.upper().startswith("SITE") or len(sname) <= 5
                    plan.append(("p25", short(f"{fav} {sname}" if generic else sname), ok))
        if not plan:
            continue
        base = short(fav if fav.upper().startswith(prefix.upper().strip() + " ") else prefix + fav)
        chunk, zi = [], 1
        for k in range(0, len(plan), 80):
            part = plan[k:k + 80]
            zname = base if k == 0 else short(f"{prefix}{fav}"[:13]) + f" {k // 80 + 1}"
            chunk.append((zname, part))
        for zname, part in chunk:
            log(f"zone {zname!r}: {len(part)} channels")
            if dry_run:
                continue
            z = cp.add_zone(zname)
            made["zones"] += 1
            for kind, name, data in part:
                if kind == "fm":
                    hz, wide = data
                    if hz in by_hz:
                        cp.zone_add(z, by_hz[hz])
                        made["shared"] = made.get("shared", 0) + 1
                    else:
                        by_hz[hz] = cp.add_fm_channel(name, hz, wide, z)
                        made["channels"] += 1
                else:
                    # One system a network: sites named for the same agency (WAPOL), or sharing a frequency, are one
                    key = "WAPOL" if "WAPO" in name.upper() else None   # (names cut to 16 may end "WAPO")
                    for k, (sn, _, fz) in systems.items():
                        if key is None and set(data) & fz:
                            key = k
                    key = key or name
                    if key in systems:
                        sn, ch, fz = systems[key]
                        new = [hz for hz in data if hz not in fz]
                        if new:
                            cps = cp.control_channels(sn)
                            cp.replace(sn, M.CLS_CHANNEL, cps + [M.Entry.control(sn, hz) for hz in new][:64 - len(cps)], True)
                            fz |= set(new)
                        cp.zone_add(z, ch)
                        made["shared"] = made.get("shared", 0) + 1
                        continue
                    if made["systems"] >= max_new:
                        skipped.append((fav, name, data[0], "no system left: the radio runs 8 trunked systems"))
                        continue
                    sname = "WAPOL P25" if key == "WAPOL" else name
                    n = cp.new_system(sname)
                    cp.replace(n, M.CLS_CHANNEL, [M.Entry.control(n, hz) for hz in data[:64]], True)
                    cp.systems[n].options = M.OPT_SKIP_ENC | M.OPT_LINGER
                    ch = cp.add_trunk_channel(sname, n, 0, z, True)
                    systems[key] = (n, ch, set(data))
                    made["systems"] += 1
                    made["trunked"] += 1
    return made, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export")
    ap.add_argument("codeplug")
    ap.add_argument("--out")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--am", action="store_true", help="the radio receives the air band in AM (private dev43rw and later)")
    a = ap.parse_args()
    cp = M.Codeplug.load(a.codeplug)
    made, skipped = apply(cp, parse(a.export), a.prefix, a.dry_run, a.am)
    print()
    print(f"made: {made}")
    print(f"left out: {len(skipped)}")
    for fav, label, hz, why in skipped:
        print(f"  {fav[:20]:<20} {label[:28]:<28} {hz / 1e6:10.4f}  {why}")
    if not a.dry_run and a.out:
        cp.save(a.out)
        u = cp.usage()
        print(f"\nwrote {a.out}: {len(cp.channels())} channels, {len(cp.zones())} zones, {len(cp.systems)} systems; "
              f"settings blocks {u['first']} and {u['second']} of 4096")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""The Open25 CSV: a codeplug's talk groups, RX group lists, channels and zones in one spreadsheet-friendly file, to
export, edit and import again (the codeplug editor's Import / Export menus).

    python tools/open25_csv.py export CODEPLUG.bin OUT.csv
    python tools/open25_csv.py import IN.csv CODEPLUG.bin --out NEW.bin

One row a thing; the Type column says which. Columns:
  Type        talkgroup | rxlist | channel | zone
  Name        16 characters on the radio
  Mode        channel: FM, P25, DMR, P25 trunk, DMR trunk
  RX MHz      channel: the receive frequency (trunked channels: blank, the system's)
  Bandwidth   FM channel: 12.5 or 25
  NAC         P25 channel: hex, F7E = any
  Color code  DMR channel: 0-15
  Timeslot    DMR channel: 1 or 2
  System      trunked channel: the trunked system's name (it must be in the codeplug)
  Talk group  talkgroup: its number; trunked channel: the one talk group it follows (instead of an RX list)
  RX list     channel: the RX group list's name
  Follow all  trunked channel: yes / no
  Members     rxlist: talk group numbers; zone: channel names (in order); separated by ;
Import adds: talk groups by number (a known number keeps its name), lists, channels and zones by name, each time new
(nothing already in the codeplug is changed or removed). Receive only, always.
"""
import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpmodel as M  # noqa: E402

COLS = ["Type", "Name", "Mode", "RX MHz", "Bandwidth", "NAC", "Color code", "Timeslot", "System", "Talk group",
        "RX list", "Follow all", "Members"]


def _mode(cp, c):
    k = c.kind
    if k == M.KIND_P25_TRUNK:
        return "P25 trunk"
    if k == M.KIND_DMR_TRUNK:
        return "DMR trunk"
    if k == M.KIND_P25_CONV:
        return "P25"
    if k is None:
        return "DMR" if c.dmr else "FM"
    return M.KIND_NAMES.get(k, f"kind {k}")


def export(cp, path):
    contacts, lists = cp.contacts(), cp.rx_lists()
    rows = []
    for i, (name, tg, t) in sorted(contacts.items(), key=lambda x: x[1][1]):
        rows.append({"Type": "talkgroup", "Name": name, "Talk group": tg})
    for n, (name, members) in sorted(lists.items()):
        rows.append({"Type": "rxlist", "Name": name,
                     "Members": ";".join(str(contacts[m][1]) for m in members if m in contacts)})
    for c in cp.channels():
        if not c.used:
            continue
        mode = _mode(cp, c)
        r = {"Type": "channel", "Name": c.name, "Mode": mode}
        if mode in ("FM", "P25", "DMR"):
            r["RX MHz"] = M.mhz(c.rx_hz)
        if mode == "FM":
            r["Bandwidth"] = "25" if cp.channel_wide(c.n) else "12.5"
        if mode == "P25":
            r["NAC"] = f"{cp.p25_nac(c.n):03X}"
        if mode == "DMR":
            r["Color code"], r["Timeslot"] = cp.dmr_fields(c.n)
        if mode.endswith("trunk"):
            s = cp.systems.get(c.system) if c.system is not None else None
            r["System"] = s.name if s else ""
            r["Follow all"] = "yes" if c.follow_all else "no"
        if c.contact in contacts:
            r["Talk group"] = contacts[c.contact][1]
        if c.rx_list in lists:
            r["RX list"] = lists[c.rx_list][0]
        rows.append(r)
    for z, name, members in cp.zones():
        rows.append({"Type": "zone", "Name": name, "Members": ";".join(cp.channel(n).name for n in members)})
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def import_(cp, path, log=print):
    """Adds what the file holds; returns (made, skipped [(type, name, why)])"""
    made = {"talkgroups": 0, "rxlists": 0, "channels": 0, "zones": 0}
    skipped = []
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig", newline="")))
    known = {tg: i for i, (_, tg, t) in cp.contacts().items() if t == 0}
    names = {}
    for r in rows:
        if (r.get("Type") or "").strip().lower() == "talkgroup":
            names[int(r["Talk group"])] = (r.get("Name") or "").strip()[:16]

    def contact(tg):
        if tg not in known:
            known[tg] = cp.add_contact(names.get(tg) or f"TG {tg}", tg)
            made["talkgroups"] += 1
        return known[tg]

    for tg in names:
        contact(tg)
    lists = {}
    for r in rows:
        if (r.get("Type") or "").strip().lower() != "rxlist":
            continue
        tgs = [int(x) for x in (r.get("Members") or "").replace(",", ";").split(";") if x.strip()]
        try:
            lists[r["Name"].strip()] = cp.add_rx_list(r["Name"].strip()[:16], [contact(t) for t in tgs])
            made["rxlists"] += 1
        except (ValueError, M.CodeplugError) as e:
            skipped.append(("rxlist", r["Name"], str(e)))
    existing_lists = {name: n for n, (name, _) in cp.rx_lists().items()}
    by_name = {}
    sys_by_name = {s.name: n for n, s in cp.systems.items()}
    for r in rows:
        if (r.get("Type") or "").strip().lower() != "channel":
            continue
        name, mode = r["Name"].strip()[:16], (r.get("Mode") or "FM").strip()
        try:
            if mode in ("FM", "P25", "DMR"):
                hz = M.parse_mhz(r.get("RX MHz") or "")
                if not hz:
                    raise ValueError("no RX MHz")
                if mode == "FM":
                    n = cp.add_fm_channel(name, hz, wide=(r.get("Bandwidth") or "").strip() == "25")
                elif mode == "P25":
                    n = cp.add_p25_channel(name, hz, int((r.get("NAC") or "F7E").strip() or "F7E", 16))
                else:
                    n = cp.add_dmr_channel(name, hz, cc=int(r.get("Color code") or 1), ts=int(r.get("Timeslot") or 1))
            elif mode == "P25 trunk":
                sysn = sys_by_name.get((r.get("System") or "").strip())
                if sysn is None:
                    raise ValueError(f"no trunked system named {r.get('System')!r} in the codeplug")
                tg = (r.get("Talk group") or "").strip()
                n = cp.add_trunk_channel(name, sysn, contact=contact(int(tg)) if tg else 0,
                                         follow_all=(r.get("Follow all") or "").strip().lower() == "yes")
            elif mode == "DMR trunk":
                sysn = sys_by_name.get((r.get("System") or "").strip())
                if sysn is None:
                    raise ValueError(f"no trunked system named {r.get('System')!r} in the codeplug")
                n = cp.add_t3_channel(name, sysn)
            else:
                raise ValueError(f"mode {mode!r} not understood")
            rl = (r.get("RX list") or "").strip()
            if rl:
                ln = lists.get(rl) or existing_lists.get(rl)
                if ln:
                    cp.set_channel_rx_list(n, ln)
            by_name.setdefault(name, n)
            made["channels"] += 1
        except (ValueError, M.CodeplugError) as e:
            skipped.append(("channel", name, str(e)))
    all_names = {}
    for c in cp.channels():
        if c.used:
            all_names.setdefault(c.name, c.n)
    for r in rows:
        if (r.get("Type") or "").strip().lower() != "zone":
            continue
        try:
            members = []
            for nm in (r.get("Members") or "").split(";"):
                nm = nm.strip()[:16]
                if not nm:
                    continue
                n = by_name.get(nm) or all_names.get(nm)
                if n is None:
                    skipped.append(("zone member", f"{r['Name']} / {nm}", "no channel of that name"))
                    continue
                members.append(n)
            z = cp.add_zone(r["Name"].strip()[:16])
            cp.zone_set(z, members[:80])
            made["zones"] += 1
            log(f"zone {r['Name']!r}: {len(members[:80])} channels")
        except (ValueError, M.CodeplugError) as e:
            skipped.append(("zone", r["Name"], str(e)))
    return made, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("codeplug")
    e.add_argument("csv")
    i = sub.add_parser("import")
    i.add_argument("csv")
    i.add_argument("codeplug")
    i.add_argument("--out", required=True)
    a = ap.parse_args()
    cp = M.Codeplug.load(a.codeplug)
    if a.cmd == "export":
        print(f"{export(cp, a.csv)} rows written to {a.csv}")
        return
    made, skipped = import_(cp, a.csv)
    print("made:", made)
    for t, n, why in skipped:
        print(f"  left out {t} {n}: {why}")
    u = cp.usage()
    if not u["ok"]:
        sys.exit("the codeplug would not fit: " + u["error"])
    cp.save(a.out)
    print("wrote", a.out)


if __name__ == "__main__":
    main()

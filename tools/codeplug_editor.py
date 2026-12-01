#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
"""Codeplug editor for Open25 on the DM-32UV: read the radio, edit trunked systems and channels, write it back.

    python tools/codeplug_editor.py [codeplug.bin] [--port COM17]

Read from radio / Write to radio run cps_client.py (RadioFoundry's tools/) over the programming cable with the whole
EEPROM range, so the settings area's second block (r15-trunk-dev5 and later) goes too. Writing backs the radio up
first, then verifies. Saving lays the settings area out the way rfkv_pack.py's pack does: no separate step.

Systems are created listen only and trunked channels receive only; this editor has no switch to change that.
"""
import argparse
import datetime
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpmodel as M  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OFFSET = "0x700000"


def find_cps_client():
    for d in (os.environ.get("RFOUNDRY_TOOLS"), os.path.join(HERE, "upstream", "tools"),
              os.path.join(HERE, "..", "upstream", "tools"), r"C:\o25\upstream\tools"):
        if d and os.path.isfile(os.path.join(d, "cps_client.py")):
            return os.path.abspath(os.path.join(d, "cps_client.py"))
    return None


def work_dir(*parts):
    base = os.environ.get("OPEN25_HOME") or (r"C:\o25" if os.path.isdir(r"C:\o25") else HERE)
    d = os.path.join(base, *parts)
    os.makedirs(d, exist_ok=True)
    return d


def stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def list_ports():
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    out = []
    for p in lp.comports():
        desc = p.description or ""
        if "bluetooth" in desc.lower():
            continue
        usb = p.vid is not None
        out.append((0 if usb else 1, p.device, f"{p.device}  {desc}"))
    out.sort()
    return [(dev, label) for _, dev, label in out]


def hexfield(v, width, any_value=None):
    return "" if v is None or v == any_value else f"{v:0{width}X}"


def parse_hex(s, any_value=None, maxv=None):
    s = s.strip()
    if not s or s.lower() == "any":
        return any_value
    v = int(s, 16)
    if maxv is not None and not 0 <= v <= maxv:
        raise ValueError(f"{s} is out of range (max {maxv:X})")
    return v


# ── a small form dialog ──
class Form(simpledialog.Dialog):
    """fields: [(key, label, initial, kind)] kind: "str", "choice:<a|b|c>", "bool", "text" """

    def __init__(self, parent, title, fields, note=None):
        self.fields, self.note, self.result = fields, note, None
        super().__init__(parent, title)

    def body(self, master):
        self.vars = {}
        first = None
        r = 0
        if self.note:
            ttk.Label(master, text=self.note, wraplength=420, justify="left").grid(row=r, column=0, columnspan=2,
                                                                                  sticky="w", pady=(0, 8))
            r += 1
        for key, label, init, kind in self.fields:
            ttk.Label(master, text=label).grid(row=r, column=0, sticky="nw", padx=(0, 8), pady=2)
            if kind == "bool":
                v = tk.BooleanVar(value=bool(init))
                w = ttk.Checkbutton(master, variable=v)
            elif kind.startswith("choice:"):
                opts = kind[7:].split("|")
                v = tk.StringVar(value=init if init in opts else (opts[0] if opts else ""))
                w = ttk.Combobox(master, textvariable=v, values=opts, state="readonly", width=40)
            elif kind == "text":
                v = None
                w = tk.Text(master, width=46, height=10)
                w.insert("1.0", init or "")
            else:
                v = tk.StringVar(value="" if init is None else str(init))
                w = ttk.Entry(master, textvariable=v, width=44)
            w.grid(row=r, column=1, sticky="we", pady=2)
            self.vars[key] = (v, w, kind)
            first = first or w
            r += 1
        return first

    def apply(self):
        out = {}
        for key, (v, w, kind) in self.vars.items():
            out[key] = w.get("1.0", "end").strip() if kind == "text" else v.get()
        self.result = out


# ── the editor ──
class Editor(tk.Tk):
    def __init__(self, path=None, port=None):
        super().__init__()
        self.title("Open25 codeplug editor")
        self.geometry("1180x760")
        self.minsize(900, 600)
        self.cp = None
        self.path = None
        self.busy = False
        self.events = queue.Queue()
        self.cps = find_cps_client()
        self._build(port)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._pump)
        if path:
            self.open_path(path)
        else:
            self.refresh()

    # ── layout ──
    def _build(self, port):
        top = ttk.Frame(self, padding=(8, 6))
        top.pack(fill="x")
        ttk.Label(top, text="Port").pack(side="left")
        self.port = tk.StringVar(value=port or "")
        self.port_box = ttk.Combobox(top, textvariable=self.port, width=34)
        self.port_box.pack(side="left", padx=4)
        ttk.Button(top, text="↻", width=3, command=self.scan_ports).pack(side="left")
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=8)
        self.b_read = ttk.Button(top, text="Read from radio", command=self.read_radio)
        self.b_read.pack(side="left", padx=2)
        self.b_write = ttk.Button(top, text="Write to radio", command=self.write_radio)
        self.b_write.pack(side="left", padx=2)
        self.backup = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Back up radio first", variable=self.backup).pack(side="left", padx=6)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(top, text="Open…", command=self.open_file).pack(side="left", padx=2)
        ttk.Button(top, text="Save", command=self.save).pack(side="left", padx=2)
        ttk.Button(top, text="Save as…", command=self.save_as).pack(side="left", padx=2)

        bar = ttk.Frame(self, padding=(8, 0))
        bar.pack(fill="x")
        self.status = tk.StringVar(value="Read from the radio or open a codeplug file.")
        ttk.Label(bar, textvariable=self.status).pack(side="left")
        self.prog = ttk.Progressbar(bar, length=220, maximum=100)
        self.prog.pack(side="right")

        space = ttk.Frame(self, padding=(8, 4))
        space.pack(fill="x")
        self.space1 = ttk.Progressbar(space, length=160, maximum=4096)
        self.space2 = ttk.Progressbar(space, length=160, maximum=4096)
        self.space_txt = tk.StringVar()
        ttk.Label(space, text="Settings block 1").pack(side="left")
        self.space1.pack(side="left", padx=4)
        ttk.Label(space, text="block 2").pack(side="left", padx=(8, 0))
        self.space2.pack(side="left", padx=4)
        ttk.Label(space, textvariable=self.space_txt).pack(side="left", padx=8)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=6)
        self._systems_tab()
        self._channels_tab()
        self._zones_tab()
        self.scan_ports()

    def _tree(self, parent, cols, widths, height=8):
        f = ttk.Frame(parent)
        t = ttk.Treeview(f, columns=cols, show="headings", height=height, selectmode="extended")
        for c, w in zip(cols, widths):
            t.heading(c, text=c)
            t.column(c, width=w, anchor="w", stretch=c == cols[-1])
        sb = ttk.Scrollbar(f, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return f, t

    def _buttons(self, parent, spec):
        f = ttk.Frame(parent)
        for text, cmd in spec:
            ttk.Button(f, text=text, command=cmd).pack(side="left", padx=2, pady=2)
        return f

    def _systems_tab(self):
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Trunked systems")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="Systems").pack(anchor="w")
        self.sys_list = tk.Listbox(left, width=28, height=20, exportselection=False)
        self.sys_list.pack(fill="y", expand=True)
        self.sys_list.bind("<<ListboxSelect>>", lambda e: self.show_system())
        self._buttons(left, [("New system…", self.new_system), ("Delete", self.delete_system)]).pack(anchor="w")

        right = ttk.Frame(tab, padding=(10, 0))
        right.pack(side="left", fill="both", expand=True)
        form = ttk.LabelFrame(right, text="System", padding=6)
        form.pack(fill="x")
        self.sv = {k: tk.StringVar() for k in ("name", "wacn", "sysid", "nac", "hold", "roam", "own")}
        self.sb = {k: tk.BooleanVar() for k in ("skip_enc", "plan_only", "no_reg", "site_scan", "motorola", "linger")}
        rows = [("Name", "name", 18), ("WACN (hex, blank = any)", "wacn", 8), ("System ID (hex, blank = any)", "sysid", 6),
                ("Control channel NAC (hex, blank = any)", "nac", 6), ("Hold after a call (s)", "hold", 4),
                ("Change site below (dBm, 0 = radio's)", "roam", 4), ("Unit ID on this system (0 = radio's)", "own", 10)]
        for i, (label, key, w) in enumerate(rows):
            ttk.Label(form, text=label).grid(row=i // 2, column=(i % 2) * 2, sticky="w", padx=(0, 6), pady=2)
            ttk.Entry(form, textvariable=self.sv[key], width=w + 6).grid(row=i // 2, column=(i % 2) * 2 + 1,
                                                                         sticky="w", padx=(0, 18))
        r = (len(rows) + 1) // 2
        ttk.Checkbutton(form, text="Skip encrypted calls", variable=self.sb["skip_enc"]).grid(row=r, column=0, sticky="w")
        ttk.Checkbutton(form, text="Use only the programmed channel plan", variable=self.sb["plan_only"]).grid(
            row=r, column=1, sticky="w")
        ttk.Checkbutton(form, text="Don't register", variable=self.sb["no_reg"]).grid(row=r, column=2, sticky="w")
        ttk.Checkbutton(form, text="Scan sites while idle (dev9+)", variable=self.sb["site_scan"]).grid(
            row=r, column=3, sticky="w")
        ttk.Checkbutton(form, text="Motorola system: grants, patches (dev16+)", variable=self.sb["motorola"]).grid(
            row=r + 2, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(form, text="Stay on the voice channel for replies (dev16+)", variable=self.sb["linger"]).grid(
            row=r + 2, column=2, columnspan=2, sticky="w")
        ttk.Label(form, text="Listen only: this editor never turns transmit on.", foreground="#666").grid(
            row=r + 1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Button(form, text="Apply", command=self.apply_system).grid(row=r + 1, column=3, sticky="e")

        cc = ttk.LabelFrame(right, text="Control channels (hunted in this order; first is primary)", padding=6)
        cc.pack(fill="both", expand=True, pady=(8, 0))
        f, self.cc_tree = self._tree(cc, ("#", "RX MHz", "TX MHz", "Channel no.", "Site group"), (40, 110, 110, 100, 90),
                                     height=9)
        f.pack(fill="both", expand=True)
        self.cc_tree.bind("<Double-1>", lambda e: self.edit_cc())
        self._buttons(cc, [("Add…", self.add_cc), ("Paste list…", self.paste_cc), ("Edit…", self.edit_cc),
                           ("Remove", self.remove_cc), ("Up", lambda: self.move_cc(-1)),
                           ("Down", lambda: self.move_cc(1))]).pack(anchor="w")

        low = ttk.Frame(right)
        low.pack(fill="x", pady=(8, 0))
        pl = ttk.LabelFrame(low, text="Channel plan (optional; learned from the control channel if empty)", padding=6)
        pl.pack(side="left", fill="both", expand=True)
        f, self.plan_tree = self._tree(pl, ("Iden", "Base MHz", "Spacing kHz", "TX offset MHz", "Type"),
                                       (40, 100, 90, 100, 60), height=4)
        f.pack(fill="both", expand=True)
        self._buttons(pl, [("Add…", self.add_plan), ("Remove", self.remove_plan)]).pack(anchor="w")
        chs = ttk.LabelFrame(low, text="Channels on this system", padding=6)
        chs.pack(side="left", fill="both", padx=(8, 0))
        self.sys_ch_txt = tk.StringVar()
        ttk.Label(chs, textvariable=self.sys_ch_txt, wraplength=260, justify="left").pack(anchor="w")
        self._buttons(chs, [("New channel…", self.new_channel)]).pack(anchor="w", pady=(6, 0))

    def _channels_tab(self):
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Channels")
        f, self.ch_tree = self._tree(tab, ("#", "Name", "Mode", "RX MHz", "System", "Follow all", "Talk group",
                                           "RX group list", "Zones"),
                                     (50, 150, 80, 100, 90, 70, 120, 140, 200), height=22)
        f.pack(fill="both", expand=True)
        self.ch_tree.bind("<Double-1>", lambda e: self.rename_channel())
        self._buttons(tab, [("New trunked channel…", self.new_channel), ("Rename…", self.rename_channel),
                            ("Follow all: on", lambda: self.follow(True)),
                            ("Follow all: off", lambda: self.follow(False)),
                            ("Follow all on every trunked channel", self.follow_everything),
                            ("Make trunked…", self.make_trunked), ("Talk group…", self.set_tg),
                            ("Add to zone…", self.add_to_zone), ("Delete", self.delete_channels)]).pack(anchor="w")
        ttk.Label(tab, foreground="#666", wraplength=1000, justify="left",
                  text="A trunked channel follows every talk group of its system with Follow all on; off, only its "
                       "Talk group (the record's contact, else the RX group list's first group) and, on "
                       "r15-trunk-dev6 and later, every group of its RX group list.").pack(anchor="w", pady=(4, 0))

    def _zones_tab(self):
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Zones")
        f, self.zone_tree = self._tree(tab, ("Slot", "Name", "Channels"), (50, 160, 800), height=20)
        f.pack(fill="both", expand=True)
        self._buttons(tab, [("New zone…", self.new_zone)]).pack(anchor="w")

    # ── refresh ──
    def refresh(self):
        cp = self.cp
        for t in (self.ch_tree, self.zone_tree):
            t.delete(*t.get_children())
        if cp is None:
            self.sys_list.delete(0, "end")
            self.show_system()
            return
        sel = self.cur_sys()
        self.sys_list.delete(0, "end")
        self.sys_ids = []
        for n, s in sorted(cp.systems.items()):
            self.sys_ids.append(n)
            self.sys_list.insert("end", f"{n}: {s.name or '(no name)'}  [{M.SYS_TYPES.get(s.type, s.type)}]")
        if self.sys_ids:
            i = self.sys_ids.index(sel) if sel in self.sys_ids else 0
            self.sys_list.selection_clear(0, "end")
            self.sys_list.selection_set(i)
        self.show_system()
        contacts, lists = cp.contacts(), cp.rx_lists()
        zones = cp.zones()
        zmap = {}
        for z, name, members in zones:
            for m in members:
                zmap.setdefault(m, []).append(name)
        for c in cp.channels():
            s = cp.systems.get(c.system) if c.system is not None else None
            k = c.kind
            ct = contacts.get(c.contact)
            rl = lists.get(c.rx_list)
            if not ct and k == M.KIND_P25_TRUNK:
                first = next((contacts[m] for m in (rl[1] if rl else []) if m in contacts and contacts[m][2] == 0), None)
                tg = f"list: {first[0]} ({first[1]})" if first else "TG 1 (no contact)"
            else:
                tg = f"{ct[0]} ({ct[1]})" if ct else ""
            self.ch_tree.insert("", "end", iid=str(c.n), values=(
                c.n, c.name, c.mode_text(), M.mhz(c.rx_hz), s.name if s else "",
                ("yes" if c.follow_all else "no") if k == M.KIND_P25_TRUNK else "",
                tg, rl[0] if rl else "", ", ".join(zmap.get(c.n, []))))
        for z, name, members in zones:
            self.zone_tree.insert("", "end", iid=str(z), values=(z, name, ", ".join(map(str, members))))
        self.show_space()

    def show_space(self):
        if self.cp is None:
            self.space_txt.set("")
            return
        u = self.cp.usage()
        if not u["ok"]:
            self.space_txt.set("FULL: " + u["error"])
            return
        self.space1["value"], self.space2["value"] = u["first"], u["second"]
        self.space_txt.set(f"{u['first']}/4096 and {u['second']}/4096 bytes used, "
                           f"{2 * 4080 - (u['first'] + u['second'] - 32)} free; "
                           f"system entries {u['entries']}/{u['entry_keys']}" + ("  • unsaved changes" if
                                                                                  self.cp.dirty else ""))

    def cur_sys(self):
        sel = self.sys_list.curselection()
        return self.sys_ids[sel[0]] if sel and getattr(self, "sys_ids", None) else None

    def show_system(self):
        n = self.cur_sys()
        for t in (self.cc_tree, self.plan_tree):
            t.delete(*t.get_children())
        s = self.cp.systems.get(n) if self.cp and n is not None else None
        if s is None:
            for v in self.sv.values():
                v.set("")
            self.sys_ch_txt.set("")
            return
        p25 = s.type == M.KIND_P25_TRUNK
        self.sv["name"].set(s.name)
        self.sv["own"].set(str(s.own_id))
        if p25:
            self.sv["wacn"].set(hexfield(s.wacn, 5, 0xFFFFFF))
            self.sv["sysid"].set(hexfield(s.sysid, 3, 0xFFFF))
            self.sv["nac"].set(hexfield(s.nac, 3))
            self.sv["hold"].set(str(s.hold_s))
            self.sv["roam"].set(str(s.roam_dbm))
            self.sb["skip_enc"].set(bool(s.options & M.OPT_SKIP_ENC))
            self.sb["plan_only"].set(bool(s.options & M.OPT_PLAN_ONLY))
            self.sb["no_reg"].set(bool(s.options & M.OPT_NO_REG))
            self.sb["site_scan"].set(bool(s.options & M.OPT_SITE_SCAN))
            self.sb["motorola"].set(bool(s.options & M.OPT_MOTOROLA))
            self.sb["linger"].set(bool(s.options & M.OPT_LINGER))
        for i, e in enumerate(self.cp.control_channels(n)):
            chan, rx, tx = e.chan_fields()
            self.cc_tree.insert("", "end", iid=str(i), values=(
                i + 1, M.mhz(rx), M.mhz(tx) or "auto", f"{chan >> 12}-{chan & 0xFFF}" if chan else "",
                "system" if e.group == 0xFF else e.group))
        for i, e in enumerate(self.cp.plan_rows(n)):
            base, sp, off, bw, tdma, slots = e.plan_fields()
            self.plan_tree.insert("", "end", iid=str(i), values=(
                e.group, M.mhz(base), f"{sp / 1000:g}", f"{off / 1e6:+g}" if off else "auto", "TDMA" if tdma else "FDMA"))
        chs = self.cp.system_channels(n)
        self.sys_ch_txt.set(f"{len(chs)} channels: " + ", ".join(c.name for c in chs[:12]) +
                            (" …" if len(chs) > 12 else "") if chs else "No channels yet: add one so you can select "
                            "this system on the radio.")

    def changed(self):
        self.refresh()

    def need(self):
        if self.cp is None:
            messagebox.showinfo("No codeplug", "Read from the radio or open a codeplug file first.", parent=self)
            return False
        return True

    # ── systems ──
    def new_system(self):
        if not self.need():
            return
        r = Form(self, "New P25 trunked system", [
            ("name", "Name", "", "str"), ("wacn", "WACN (hex, blank = any)", "", "str"),
            ("sysid", "System ID (hex, blank = any)", "", "str"),
            ("ccs", "Control channels (MHz, one per line or comma separated)", "", "text")],
            note="From RadioReference: the system's WACN and System ID, and its control channel frequencies (the "
                 "site you can hear first). You can add more later.").result
        if not r:
            return
        try:
            freqs = [M.parse_mhz(x) for x in re.split(r"[\s,;]+", r["ccs"]) if x.strip()]
            wacn = parse_hex(r["wacn"], 0xFFFFFF, 0xFFFFF)
            sysid = parse_hex(r["sysid"], 0xFFFF, 0xFFF)
        except ValueError as e:
            messagebox.showerror("New system", str(e), parent=self)
            return
        n = self.cp.new_system(r["name"].strip() or "System")
        s = self.cp.systems[n]
        s.wacn, s.sysid = wacn, sysid
        self.cp.replace(n, M.CLS_CHANNEL, [M.Entry.control(n, f) for f in freqs], True)
        self.refresh()
        self.sys_list.selection_clear(0, "end")
        self.sys_list.selection_set(self.sys_ids.index(n))
        self.show_system()
        if messagebox.askyesno("New system", "Add a channel for this system now? (A system needs a channel to be "
                                             "selectable on the radio.)", parent=self):
            self.new_channel()

    def delete_system(self):
        n = self.cur_sys()
        if n is None:
            return
        chs = self.cp.system_channels(n)
        msg = f"Delete system {self.cp.systems[n].name} and its control channels?"
        if chs:
            ans = messagebox.askyesnocancel("Delete system", msg + f"\n\nIt has {len(chs)} channels. Yes deletes "
                                                                   "them too; No keeps them as plain receive-only "
                                                                   "DMR channels.", parent=self)
            if ans is None:
                return
            self.cp.delete_system(n, channels_too=ans)
        elif messagebox.askyesno("Delete system", msg, parent=self):
            self.cp.delete_system(n)
        self.changed()

    def apply_system(self):
        n = self.cur_sys()
        if n is None:
            return
        s = self.cp.systems[n]
        try:
            s.name = self.sv["name"].get().strip()[:16]
            s.own_id = int(self.sv["own"].get() or 0)
            if s.type == M.KIND_P25_TRUNK:
                s.wacn = parse_hex(self.sv["wacn"].get(), 0xFFFFFF, 0xFFFFF)
                s.sysid = parse_hex(self.sv["sysid"].get(), 0xFFFF, 0xFFF)
                s.nac = parse_hex(self.sv["nac"].get(), None, 0xFFF)
                s.hold_s = max(0, min(255, int(self.sv["hold"].get() or 0)))
                s.roam_dbm = max(-128, min(0, int(self.sv["roam"].get() or 0)))
                s.options = (M.OPT_SKIP_ENC if self.sb["skip_enc"].get() else 0) | \
                    (M.OPT_PLAN_ONLY if self.sb["plan_only"].get() else 0) | \
                    (M.OPT_NO_REG if self.sb["no_reg"].get() else 0) |                     (M.OPT_SITE_SCAN if self.sb["site_scan"].get() else 0) |                     (M.OPT_MOTOROLA if self.sb["motorola"].get() else 0) |                     (M.OPT_LINGER if self.sb["linger"].get() else 0)
        except ValueError as e:
            messagebox.showerror("System", str(e), parent=self)
            return
        self.cp.dirty = True
        self.changed()
        self.status.set(f"System {s.name} updated (not yet saved or written).")

    # control channels
    def _ccs(self):
        return self.cp.control_channels(self.cur_sys())

    def _cc_form(self, title, e=None):
        chan, rx, tx = e.chan_fields() if e else (0, 0, 0)
        r = Form(self, title, [("rx", "RX MHz", M.mhz(rx), "str"),
                               ("tx", "TX MHz (blank = from the channel plan)", M.mhz(tx), "str"),
                               ("group", "Site group (0-254, blank = whole system)",
                                "" if e is None or e.group == 0xFF else e.group, "str")]).result
        if not r:
            return None
        try:
            g = r["group"].strip()
            return M.parse_mhz(r["rx"]), M.parse_mhz(r["tx"]), int(g) if g else (0 if e is None else 0xFF)
        except ValueError as ex:
            messagebox.showerror(title, str(ex), parent=self)
            return None

    def add_cc(self):
        n = self.cur_sys()
        if n is None:
            return
        v = self._cc_form("Add control channel")
        if v and v[0]:
            self.cp.replace(n, M.CLS_CHANNEL, self._ccs() + [M.Entry.control(n, v[0], v[1], 0, v[2])], True)
            self.changed()

    def paste_cc(self):
        n = self.cur_sys()
        if n is None:
            return
        r = Form(self, "Paste control channels", [("ccs", "MHz, one per line or comma separated", "", "text"),
                                                   ("replace", "Replace the current list", False, "bool")],
                 note="Paste a site's control channel list (e.g. from RadioReference). Frequencies already in the "
                      "list are skipped.").result
        if not r:
            return
        try:
            freqs = [M.parse_mhz(x) for x in re.split(r"[\s,;]+", r["ccs"]) if x.strip()]
        except ValueError as e:
            messagebox.showerror("Paste", str(e), parent=self)
            return
        old = [] if r["replace"] else self._ccs()
        have = {e.chan_fields()[1] for e in old}
        new = old + [M.Entry.control(n, f) for f in dict.fromkeys(freqs) if f not in have]
        self.cp.replace(n, M.CLS_CHANNEL, new, True)
        self.changed()
        self.status.set(f"{len(new) - len(old)} control channels added; {len(new)} in all. The radio hunts the "
                        f"first 64." if len(new) > 64 else f"{len(new) - len(old)} control channels added.")

    def edit_cc(self):
        sel = self.cc_tree.selection()
        if not sel:
            return
        e = self._ccs()[int(sel[0])]
        v = self._cc_form("Edit control channel", e)
        if v and v[0]:
            chan = e.chan_fields()[0]
            e.set_chan_fields(chan, v[0], v[1])
            e.group = v[2]
            self.cp.dirty = True
            self.changed()

    def remove_cc(self):
        sel = {int(i) for i in self.cc_tree.selection()}
        if sel:
            n = self.cur_sys()
            self.cp.replace(n, M.CLS_CHANNEL, [e for i, e in enumerate(self._ccs()) if i not in sel], True)
            self.changed()

    def move_cc(self, d):
        sel = self.cc_tree.selection()
        if len(sel) != 1:
            return
        i = int(sel[0])
        ccs = self._ccs()
        j = i + d
        if 0 <= j < len(ccs):
            ccs[i], ccs[j] = ccs[j], ccs[i]
            self.cp.replace(self.cur_sys(), M.CLS_CHANNEL, ccs, True)
            self.changed()
            self.cc_tree.selection_set(str(j))

    # plan rows
    def add_plan(self):
        n = self.cur_sys()
        if n is None:
            return
        r = Form(self, "Add channel plan row", [
            ("iden", "Identifier (0-15)", "0", "str"), ("base", "Base frequency MHz", "", "str"),
            ("spacing", "Channel spacing kHz", "12.5", "str"), ("off", "TX offset MHz (signed, 0 = learn)", "0", "str"),
            ("bw", "Bandwidth kHz", "12.5", "str"), ("type", "Type", "FDMA", "choice:FDMA|TDMA")]).result
        if not r:
            return
        try:
            iden = int(r["iden"])
            if not 0 <= iden <= 15:
                raise ValueError("identifier 0-15")
            row = M.Entry.plan(n, iden, M.parse_mhz(r["base"]), int(round(float(r["spacing"]) * 1000)),
                               int(round(float(r["off"]) * 1e6)), int(round(float(r["bw"]) * 1000)),
                               1 if r["type"] == "TDMA" else 0)
        except ValueError as e:
            messagebox.showerror("Plan row", str(e), parent=self)
            return
        rows = [e for e in self.cp.plan_rows(n) if e.group != iden] + [row]
        self.cp.replace(n, M.CLS_PLAN, rows)
        self.changed()

    def remove_plan(self):
        sel = {int(i) for i in self.plan_tree.selection()}
        if sel:
            n = self.cur_sys()
            self.cp.replace(n, M.CLS_PLAN, [e for i, e in enumerate(self.cp.plan_rows(n)) if i not in sel])
            self.changed()

    # ── channels ──
    def sel_channels(self):
        return [int(i) for i in self.ch_tree.selection()]

    def sys_choices(self):
        return [f"{n}: {s.name}" for n, s in sorted(self.cp.systems.items()) if s.type == M.KIND_P25_TRUNK]

    def zone_choices(self):
        return ["(none)"] + [f"{z}: {name}" for z, name, _ in self.cp.zones()] + ["(new zone)"]

    def _zone_pick(self, v):
        if v == "(none)":
            return None
        if v == "(new zone)":
            name = simpledialog.askstring("New zone", "Zone name", parent=self)
            return self.cp.add_zone(name.strip()[:16]) if name else None
        return int(v.split(":")[0])

    def new_channel(self):
        if not self.need():
            return
        systems = self.sys_choices()
        if not systems:
            messagebox.showinfo("New channel", "Add a trunked system first.", parent=self)
            return
        cur = self.cur_sys()
        init = next((x for x in systems if cur is not None and x.startswith(f"{cur}:")), systems[0])
        r = Form(self, "New trunked channel", [
            ("name", "Name (16 characters)", "", "str"), ("sys", "System", init, "choice:" + "|".join(systems)),
            ("follow", "Follow every talk group", True, "bool"),
            ("tg", "Talk group (blank = none; used when Follow all is off)", "", "str"),
            ("zone", "Add to zone", "(none)", "choice:" + "|".join(self.zone_choices()))]).result
        if not r or not r["name"].strip():
            return
        try:
            contact = self.cp.add_contact(f"TG {int(r['tg'])}", int(r["tg"])) if r["tg"].strip() else 0
            z = self._zone_pick(r["zone"])
            n = self.cp.add_trunk_channel(r["name"].strip()[:16], int(r["sys"].split(":")[0]), contact, z, r["follow"])
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("New channel", str(e), parent=self)
            return
        self.changed()
        self.status.set(f"Channel {n} added.")

    def rename_channel(self):
        sel = self.sel_channels()
        if len(sel) != 1:
            return
        c = self.cp.channel(sel[0])
        name = simpledialog.askstring("Rename", "Channel name (16 characters)", initialvalue=c.name, parent=self)
        if name and name.strip():
            self.cp.rename_channel(c.n, name.strip()[:16])
            self.changed()

    def follow(self, on):
        n = sum(self.cp.set_follow_all(c, on) for c in self.sel_channels())
        self.changed()
        self.status.set(f"Follow all {'on' if on else 'off'} for {n} trunked channels.")

    def follow_everything(self):
        if not self.need():
            return
        n = sum(self.cp.set_follow_all(c.n, True) for c in self.cp.channels() if c.kind == M.KIND_P25_TRUNK)
        self.changed()
        self.status.set(f"Follow all on for {n} trunked channels.")

    def make_trunked(self):
        sel = self.sel_channels()
        systems = self.sys_choices()
        if not sel or not systems:
            return
        r = Form(self, "Make trunked", [("sys", "System", systems[0], "choice:" + "|".join(systems)),
                                        ("follow", "Follow every talk group", True, "bool")],
                 note=f"{len(sel)} channel(s) become trunked channels on this system (receive only). Channels that "
                      "are trunked already just move to it.").result
        if not r:
            return
        n = int(r["sys"].split(":")[0])
        for c in sel:
            if self.cp.channel(c).kind == M.KIND_P25_TRUNK:
                self.cp.set_channel_system(c, n)
                self.cp.set_follow_all(c, r["follow"])
            else:
                self.cp.make_trunked(c, n, r["follow"])
        self.changed()

    def set_tg(self):
        sel = self.sel_channels()
        if not sel:
            return
        v = simpledialog.askstring("Talk group", "Talk group number (blank = none)", parent=self)
        if v is None:
            return
        try:
            contact = self.cp.add_contact(f"TG {int(v)}", int(v)) if v.strip() else 0
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("Talk group", str(e), parent=self)
            return
        for c in sel:
            self.cp.set_channel_contact(c, contact)
        self.changed()

    def add_to_zone(self):
        sel = self.sel_channels()
        if not sel:
            return
        r = Form(self, "Add to zone", [("zone", "Zone", "", "choice:" + "|".join(self.zone_choices()[1:]))]).result
        if not r:
            return
        try:
            z = self._zone_pick(r["zone"])
            for c in sel:
                self.cp.zone_add(z, c)
        except M.CodeplugError as e:
            messagebox.showerror("Zone", str(e), parent=self)
        self.changed()

    def delete_channels(self):
        sel = self.sel_channels()
        if sel and messagebox.askyesno("Delete", f"Delete {len(sel)} channel(s)?", parent=self):
            for c in sel:
                self.cp.delete_channel(c)
            self.changed()

    def new_zone(self):
        if not self.need():
            return
        name = simpledialog.askstring("New zone", "Zone name", parent=self)
        if name:
            try:
                self.cp.add_zone(name.strip()[:16])
            except M.CodeplugError as e:
                messagebox.showerror("Zone", str(e), parent=self)
            self.changed()

    # ── files ──
    def open_path(self, path):
        try:
            self.cp = M.Codeplug.load(path)
        except (OSError, M.CodeplugError) as e:
            messagebox.showerror("Open", f"{path}: {e}", parent=self)
            return
        self.path = path
        self.title(f"Open25 codeplug editor - {os.path.basename(path)}")
        self.status.set(f"Opened {path}: {len(self.cp.channels())} channels, {len(self.cp.systems)} systems.")
        self.refresh()

    def open_file(self):
        if not self.discard_ok():
            return
        p = filedialog.askopenfilename(parent=self, initialdir=work_dir("codeplugs"),
                                       filetypes=[("Codeplug image", "*.bin"), ("All files", "*.*")])
        if p:
            self.open_path(p)

    def save(self):
        if not self.need():
            return False
        if not self.path or os.path.dirname(os.path.abspath(self.path)) == os.path.abspath(work_dir("backup")):
            return self.save_as()
        return self._save_to(self.path)

    def save_as(self):
        if not self.need():
            return False
        p = filedialog.asksaveasfilename(parent=self, initialdir=work_dir("codeplugs"), defaultextension=".bin",
                                         initialfile=f"codeplug-{stamp()}.bin", filetypes=[("Codeplug image", "*.bin")])
        return self._save_to(p) if p else False

    def _save_to(self, p):
        try:
            self.cp.save(p)
        except (OSError, M.CodeplugError, AssertionError) as e:
            messagebox.showerror("Save", f"Not saved: {e}", parent=self)
            return False
        self.path = p
        self.title(f"Open25 codeplug editor - {os.path.basename(p)}")
        self.status.set(f"Saved {p}")
        self.show_space()
        return True

    def discard_ok(self):
        return not (self.cp and self.cp.dirty) or messagebox.askyesno(
            "Unsaved changes", "Discard the changes not yet saved or written?", parent=self)

    def on_close(self):
        if self.busy:
            messagebox.showinfo("Busy", "Wait for the radio transfer to finish.", parent=self)
            return
        if self.discard_ok():
            self.destroy()

    # ── the radio ──
    def scan_ports(self):
        ports = list_ports()
        self.port_box["values"] = [label for _, label in ports]
        if not self.port.get() and ports:
            self.port.set(ports[0][1])

    def port_name(self):
        return self.port.get().split()[0] if self.port.get().strip() else ""

    def set_busy(self, b):
        self.busy = b
        for w in (self.b_read, self.b_write):
            w.state(["disabled"] if b else ["!disabled"])

    def run_cps(self, label, *args):
        """cps_client.py in a subprocess (this thread waits): (exit code, output)"""
        cmd = [sys.executable, self.cps, "--port", self.port_name(), "--offset", OFFSET, "--regions", "codeplug",
               *args]
        self.events.put(("status", label))
        self.events.put(("prog", 0))
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out, buf = [], b""
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in b"\r\n":
                line = buf.decode("utf-8", "replace").strip()
                buf = b""
                m = re.fullmatch(r"(\d+)%", line)
                if m:
                    self.events.put(("prog", int(m.group(1))))
                elif line:
                    out.append(line)
            else:
                buf += ch
        if buf.strip():
            out.append(buf.decode("utf-8", "replace").strip())
        return p.wait(), "\n".join(out)

    def explain(self, out):
        low = out.lower()
        if "access is denied" in low or "permissionerror" in low or "could not open port" in low:
            return ("The port is in use: close the radio console (or anything else using it) and try again.\n\n" + out)
        return out

    def in_thread(self, fn):
        if not self.cps:
            messagebox.showerror("Radio", "cps_client.py not found: set RFOUNDRY_TOOLS to RadioFoundry's tools folder.",
                                 parent=self)
            return
        if not self.port_name():
            messagebox.showerror("Radio", "Pick the programming cable's COM port.", parent=self)
            return
        self.set_busy(True)

        def go():
            try:
                fn()
            except Exception as e:      # noqa: BLE001 - shown to the user
                self.events.put(("error", "Radio", str(e)))
            finally:
                self.events.put(("done",))
        threading.Thread(target=go, daemon=True).start()

    def read_radio(self):
        if not self.discard_ok():
            return
        path = os.path.join(work_dir("codeplugs"), f"radio-{stamp()}.bin")

        def job():
            rc, out = self.run_cps("Reading the radio…", "read", path)
            if rc != 0:
                self.events.put(("error", "Read", self.explain(out)))
                return
            self.events.put(("open", path))
            self.events.put(("status", f"Read the radio into {path}"))
        self.in_thread(job)

    def write_radio(self):
        if not self.need():
            return
        try:
            img = self.cp.image()
        except (M.CodeplugError, AssertionError) as e:
            messagebox.showerror("Write", f"Not written: {e}", parent=self)
            return
        u = self.cp.usage()
        if not messagebox.askokcancel("Write to radio", (
                f"Write this codeplug to the radio on {self.port_name()}?\n\n"
                f"{len(self.cp.channels())} channels, {len(self.cp.systems)} systems, settings blocks "
                f"{u['first']} and {u['second']} of 4096 bytes.\n\n"
                + ("The radio is read into the backup folder first. " if self.backup.get() else "") +
                "The radio restarts after the write. Needs Open25 r15-trunk-dev5 or later firmware."), parent=self):
            return
        out_path = os.path.join(work_dir("codeplugs"), f"written-{stamp()}.bin")
        with open(out_path, "wb") as f:
            f.write(img)
        self.cp.dirty = False
        self.path = out_path
        backup = self.backup.get()

        def job():
            if backup:
                bpath = os.path.join(work_dir("backup"), f"radio-{stamp()}.bin")
                rc, out = self.run_cps("Backing up the radio…", "read", bpath)
                if rc != 0:
                    self.events.put(("error", "Backup", "Nothing written: the backup read failed.\n\n" +
                                     self.explain(out)))
                    return
                self.events.put(("status", f"Backed up to {bpath}"))
            rc, out = self.run_cps("Writing the radio…", "write", out_path)
            if rc != 0:
                self.events.put(("error", "Write", self.explain(out)))
                return
            self.events.put(("status", "Waiting for the radio to restart…"))
            import time
            time.sleep(6)
            for attempt in range(3):
                rc, out = self.run_cps("Verifying…", "verify", out_path)
                if rc == 0 or "differ" in out:
                    break
                time.sleep(4)               # the radio still restarting: try again
            if rc == 0 and "match" in out:
                self.events.put(("info", "Write", f"Written and verified.\n\nSaved as {out_path}"))
                self.events.put(("status", f"Written and verified ({os.path.basename(out_path)})."))
            else:
                self.events.put(("error", "Verify", "The radio's codeplug differs from what was written:\n\n" + out))
        self.in_thread(job)

    def _pump(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "status":
                    self.status.set(ev[1])
                elif kind == "prog":
                    self.prog["value"] = ev[1]
                elif kind == "open":
                    self.open_path(ev[1])
                elif kind == "error":
                    self.status.set(f"{ev[1]} failed.")
                    messagebox.showerror(ev[1], ev[2][-3000:], parent=self)
                elif kind == "info":
                    messagebox.showinfo(ev[1], ev[2], parent=self)
                elif kind == "done":
                    self.set_busy(False)
                    self.prog["value"] = 0
                    self.show_space()
        except queue.Empty:
            pass
        self.after(100, self._pump)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", nargs="?")
    ap.add_argument("--port")
    a = ap.parse_args()
    Editor(a.image, a.port).mainloop()


if __name__ == "__main__":
    main()

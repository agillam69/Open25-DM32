#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Codeplug editor for Open25 on the DM-32UV: read the radio, edit trunked systems and channels, write it back.

    python tools/codeplug_editor.py [codeplug.bin] [--port COM17]

Read from radio / Write to radio use RadioFoundry's cps_client (tools/) in this process, over the programming cable,
with the whole EEPROM range, so the settings area's second block (r15-trunk-dev5 and later) goes too: no Python
program of its own runs, so the radio console's exe carries it. Writing backs the radio up first, then verifies.
Saving lays the settings area out the way rfkv_pack.py's pack does: no separate step.

Talk groups (the radio's contacts) and RX group lists are edited here too, and talk groups come in from
RadioReference exports (trs_tg_<system>.csv). The radio console opens this editor as one of its windows
(Codeplug menu) and lets go of the port while the radio is read or written.

Systems are created listen only and trunked channels receive only; this editor has no switch to change that.
"""
import argparse
import csv
import datetime
import importlib
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpmodel as M  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OFFSET = "0x700000"


def find_cps_client():
    """RadioFoundry's cps_client module (bundled in the console's exe, else from RFOUNDRY_TOOLS or the usual places),
    or None"""
    for d in (None, os.environ.get("RFOUNDRY_TOOLS"), os.path.join(HERE, "upstream", "tools"),
              os.path.join(HERE, "..", "upstream", "tools"), os.path.join(HERE, "..", "build", "upstream", "tools"),
              r"C:\o25\upstream\tools"):
        if d is not None:
            if not os.path.isfile(os.path.join(d, "cps_client.py")):
                continue
            d = os.path.abspath(d)
            if d not in sys.path:
                sys.path.insert(0, d)
        try:
            return importlib.import_module("cps_client")
        except ImportError:
            continue
    return None


TYPES = {0: "Group", 1: "Private", 2: "All call"}


def read_rr_csv(path):
    """A RadioReference talk group export (trs_tg_<system>.csv): [(tg, alpha tag, mode, category, description)]"""
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                tg = int(r.get("Decimal") or r.get("DEC") or "")
            except ValueError:
                continue
            rows.append((tg, (r.get("Alpha Tag") or "").strip(), (r.get("Mode") or "").strip(),
                         (r.get("Category") or r.get("Tag") or "").strip(), (r.get("Description") or "").strip()))
    return rows


def work_dir(*parts):
    # beside the radio console's exe when frozen (HERE is then its temporary unpack folder)
    own = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else HERE
    base = os.environ.get("OPEN25_HOME") or (r"C:\o25" if os.path.isdir(r"C:\o25") else own)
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
# The radio receives the air band in AM (dev53 and later): imports keep air band channels
AM_OK = True
# Unit IDs > Write to radio (the radio's ID database): off until it has been tried on a radio
UID_RADIO_WRITE = False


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


class Picker(simpledialog.Dialog):
    """Rows (tuples, the first an id) to pick from, with a filter; result: the ids picked, in table order"""

    def __init__(self, parent, title, cols, widths, rows, note=None, hide=None):
        self.cols, self.widths, self.rows, self.note, self.hide = cols, widths, rows, note, hide
        self.result = None
        super().__init__(parent, title)

    def body(self, master):
        r = 0
        if self.note:
            ttk.Label(master, text=self.note, wraplength=700, justify="left").grid(row=r, column=0, columnspan=3,
                                                                                  sticky="w", pady=(0, 6))
            r += 1
        ttk.Label(master, text="Filter").grid(row=r, column=0, sticky="w")
        self.q = tk.StringVar()
        e = ttk.Entry(master, textvariable=self.q, width=40)
        e.grid(row=r, column=1, sticky="w", padx=4)
        self.hide_var = tk.BooleanVar(value=bool(self.hide))
        if self.hide:
            ttk.Checkbutton(master, text=self.hide[0], variable=self.hide_var,
                            command=self.fill).grid(row=r, column=2, sticky="w")
        f = ttk.Frame(master)
        f.grid(row=r + 1, column=0, columnspan=3, sticky="nsew", pady=4)
        self.t = ttk.Treeview(f, columns=self.cols, show="headings", height=18, selectmode="extended")
        for c, w in zip(self.cols, self.widths):
            self.t.heading(c, text=c)
            self.t.column(c, width=w, anchor="w", stretch=c == self.cols[-1])
        sb = ttk.Scrollbar(f, orient="vertical", command=self.t.yview)
        self.t.configure(yscrollcommand=sb.set)
        self.t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        b = ttk.Frame(master)
        b.grid(row=r + 2, column=0, columnspan=3, sticky="w")
        ttk.Button(b, text="Select all shown", command=lambda: self.t.selection_set(self.t.get_children())).pack(
            side="left")
        self.count = tk.StringVar()
        ttk.Label(b, textvariable=self.count).pack(side="left", padx=8)
        self.t.bind("<<TreeviewSelect>>", lambda e: self.count.set(f"{len(self.t.selection())} picked"))
        self.q.trace_add("write", lambda *a: self.fill())
        self.fill()
        return e

    def fill(self):
        q = self.q.get().lower().strip()
        self.t.delete(*self.t.get_children())
        for i, row in enumerate(self.rows):
            if self.hide and self.hide_var.get() and self.hide[1](row):
                continue
            if q and q not in " ".join(str(x) for x in row).lower():
                continue
            self.t.insert("", "end", iid=str(i), values=row)

    def apply(self):
        self.result = [self.rows[int(i)][0] for i in self.t.selection()]


# ── the editor ──
class RRDialog(simpledialog.Dialog):
    """RadioReference sign-in and the system to download (its RadioReference system id, the sid in the system's
    page address: radioreference.com/db/sid/NNNN)"""

    def __init__(self, parent, cfg):
        self.cfg = cfg
        super().__init__(parent, "Download from RadioReference")

    def body(self, f):
        ttk.Label(f, text="Needs a RadioReference Premium subscription. The system id is the number in the system's "
                          "page address (radioreference.com/db/sid/NNNN).", wraplength=420, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.v = [tk.StringVar(value=str(self.cfg.get("last_sid", ""))), tk.StringVar(value=self.cfg.get("username", "")),
                  tk.StringVar(), tk.StringVar(value=self.cfg.get("app_key", ""))]
        import rr_client
        self.builtin = rr_client.builtin_key()      # a release build has its own key: nothing to type
        first = None
        for i, (label, show) in enumerate((("System id (sid)", ""), ("User name", ""), ("Password", "*"),
                                          ("Application key", "*"))):
            if i == 3 and self.builtin:
                break
            ttk.Label(f, text=label).grid(row=1 + i, column=0, sticky="w", pady=2)
            e = ttk.Entry(f, textvariable=self.v[i], show=show, width=40)
            e.grid(row=1 + i, column=1, sticky="w", pady=2)
            first = first or e
        self.keep = tk.BooleanVar(value=bool(self.cfg))
        ttk.Checkbutton(f, text="Remember the user name" + ("" if self.builtin else " and key") +
                        " on this PC (never the password)",
                        variable=self.keep).grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))
        return first

    def validate(self):
        sid, user, pw, key = (x.get().strip() for x in self.v)
        key = self.builtin or key
        if not sid.isdigit() or not user or not pw or not key:
            messagebox.showerror("RadioReference", "The system id (a number), user name" +
                                 (" and password" if self.builtin else ", password and key") + " are all needed.", parent=self)
            return False
        self.result = (int(sid), user, pw, key, self.keep.get())
        return True

    def apply(self):
        pass


class Editor(tk.Toplevel):
    """The editor window. master None: on its own (a hidden root of its own). radio_hooks (before, after): called
    around every radio transfer in the GUI thread, so the radio console can let go of the port (before returns False
    to cancel) and take it back"""

    def __init__(self, master=None, path=None, port=None, radio_hooks=None):
        self._own_root = None
        if master is None:
            master = self._own_root = tk.Tk()
            master.withdraw()
        super().__init__(master)
        self.radio_hooks = radio_hooks
        self.on_open = None             # called after a codeplug is opened (or read from the radio)
        self.title("Open25 codeplug editor")
        # every button of the top row and the tabs fits at this size; a smaller screen gets what it has
        w, h = min(1345, self.winfo_screenwidth() - 20), min(792, self.winfo_screenheight() - 90)
        self.geometry(f"{w}x{h}")
        self.minsize(min(1325, w), min(740, h))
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
        self.bind("<F1>", lambda e: self.show_help())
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
        imp = ttk.Menubutton(top, text="Import ▾")
        m = tk.Menu(imp, tearoff=False)
        m.add_command(label="Codeplug file (.bin)…", command=self.open_file)
        m.add_command(label="Open25 CSV (channels, zones, talk groups)…", command=self.import_open25_csv)
        m.add_separator()
        m.add_command(label="RadioReference talk groups CSV…", command=self.import_csv)
        m.add_command(label="RadioReference download (API)…", command=self.rr_download)
        m.add_command(label="ProScan export (Uniden favorites)…", command=self.import_proscan)
        m.add_separator()
        m.add_command(label="Motorola CPS export (CSV)… (planned)", command=self.import_motorola)
        imp["menu"] = m
        imp.pack(side="left", padx=(8, 2))
        ttk.Button(top, text="Boot screen…", command=self.boot_screen).pack(side="left", padx=2)
        exp = ttk.Menubutton(top, text="Export ▾")
        m = tk.Menu(exp, tearoff=False)
        m.add_command(label="Open25 CSV (channels, zones, talk groups)…", command=self.export_open25_csv)
        m.add_command(label="Codeplug file (.bin)…", command=self.save_as)
        exp["menu"] = m
        exp.pack(side="left", padx=2)
        ttk.Button(top, text="Close editor (back to console)", command=self.on_close).pack(side="right", padx=2)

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
        self._talkgroups_tab()
        self._rxlists_tab()
        self._zones_tab()
        self._uids_tab()
        self._keys_tab()
        self._voice_tab()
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
        self._buttons(left, [("New system…", self.new_system), ("New DMR system…", self.new_t3_system),
                             ("Delete", self.delete_system)]).pack(anchor="w")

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
                           ("Down", lambda: self.move_cc(1)), ("LCN table…", self.edit_t3_table),
                           ("Add found channels", self.add_found_t3)]
                      ).pack(anchor="w")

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
                            ("RX group list…", self.set_channel_list)]).pack(anchor="w")
        self._buttons(tab, [("Edit…", self.edit_channel),
                            ("New FM…", lambda: self.new_conv("FM")),
                            ("New P25…", lambda: self.new_conv("P25")),
                            ("New DMR…", lambda: self.new_conv("DMR")),
                            ("Add to zone…", self.add_to_zone), ("Delete", self.delete_channels)]).pack(anchor="w")
        ttk.Label(tab, foreground="#666", wraplength=1000, justify="left",
                  text="A trunked channel follows every talk group of its system with Follow all on; off, only its "
                       "Talk group (the record's contact, else the RX group list's first group) and, on "
                       "r15-trunk-dev6 and later, every group of its RX group list.").pack(anchor="w", pady=(4, 0))

    def _talkgroups_tab(self):
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Talk groups")
        f, self.tg_tree = self._tree(tab, ("#", "Name", "ID", "Type", "Used by"), (50, 160, 90, 70, 600), height=22)
        f.pack(fill="both", expand=True)
        self.tg_tree.bind("<Double-1>", lambda e: self.edit_talkgroup())
        self._buttons(tab, [("New…", self.new_talkgroup), ("Edit…", self.edit_talkgroup),
                            ("Delete", self.delete_talkgroups), ("Add to RX group list…", self.talkgroups_to_list),
                            ("Import RadioReference CSV…", self.import_csv),
                            ("Download from RadioReference…", self.rr_download)]).pack(anchor="w")
        ttk.Label(tab, foreground="#666", wraplength=1000, justify="left",
                  text="The radio shows a talk group's name here on its call screen (dev18 and later). A trunked "
                       "channel hears these through its Talk group or its RX group list, or all of them with Follow "
                       "all on.").pack(anchor="w", pady=(4, 0))

    def _rxlists_tab(self):
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="RX group lists")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="both")
        f, self.rl_tree = self._tree(left, ("#", "Name", "Talk groups", "Channels"), (40, 150, 80, 200), height=20)
        f.pack(fill="both", expand=True)
        self.rl_tree.configure(selectmode="browse")
        self.rl_tree.bind("<<TreeviewSelect>>", lambda e: self.show_list())
        self._buttons(left, [("New list…", self.new_list), ("Rename…", self.rename_list),
                             ("Delete list", self.delete_list)]).pack(anchor="w")
        right = ttk.LabelFrame(tab, text="Talk groups in the list (32 at most)", padding=6)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        f, self.rm_tree = self._tree(right, ("#", "Name", "ID"), (50, 180, 120), height=18)
        f.pack(fill="both", expand=True)
        self._buttons(right, [("Add talk groups…", self.list_add), ("Remove", self.list_remove),
                              ("Up", lambda: self.list_move(-1)), ("Down", lambda: self.list_move(1)),
                              ("Use on channels…", self.list_to_channels)]).pack(anchor="w")

    def _zones_tab(self):
        """Zones: the zone picked on the left is edited in two boxes, every channel and the zone's own, with the
        buttons between them (or drag, or double click)"""
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Zones")
        tab.rowconfigure(0, weight=1)
        tab.columnconfigure(1, weight=1, uniform="box")
        tab.columnconfigure(3, weight=1, uniform="box")
        left = ttk.LabelFrame(tab, text="Zone to edit", padding=6)
        left.grid(row=0, column=0, sticky="ns")
        b = ttk.Frame(left)
        b.pack(side="bottom", anchor="w")
        for text, cmd in (("New…", self.new_zone), ("Rename…", self.rename_zone), ("Delete", self.delete_zone)):
            ttk.Button(b, text=text, width=9, command=cmd).pack(side="left", padx=1, pady=(4, 0))
        f, self.zone_tree = self._tree(left, ("Slot", "Name", "Ch"), (40, 140, 40), height=12)
        self.zone_tree.configure(selectmode="browse")
        self.zone_tree.bind("<<TreeviewSelect>>", lambda e: self.show_zone())
        f.pack(fill="both", expand=True)

        box = ttk.LabelFrame(tab, text="All channels", padding=6)
        box.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        find = ttk.Frame(box)
        find.pack(fill="x", pady=(0, 4))
        ttk.Label(find, text="Find").pack(side="left")
        self.za_find = tk.StringVar()
        ttk.Entry(find, textvariable=self.za_find).pack(side="left", fill="x", expand=True, padx=4)
        self.za_find.trace_add("write", lambda *_: self.show_all_channels())
        cols, widths = ("#", "Name", "Mode", "MHz", "TX"), (45, 140, 80, 80, 30)
        f, self.za_tree = self._tree(box, cols, widths, height=12)
        f.pack(fill="both", expand=True)

        mid = ttk.Frame(tab, padding=6)
        mid.grid(row=0, column=2)
        for text, cmd in (("Add  →", self.zone_add_sel), ("←  Remove", self.zone_remove), (None, None),
                          ("Move up", lambda: self.zone_move(-1)), ("Move down", lambda: self.zone_move(1))):
            if text:
                ttk.Button(mid, text=text, width=12, command=cmd).pack(pady=3)
            else:
                ttk.Separator(mid).pack(fill="x", pady=8)

        self.zm_box = ttk.LabelFrame(tab, text="Zone", padding=6)
        self.zm_box.grid(row=0, column=3, sticky="nsew")
        f, self.zm_tree = self._tree(self.zm_box, cols, widths, height=12)
        f.pack(fill="both", expand=True)
        ttk.Label(tab, foreground="#666", text="Drag channels between the boxes, double click them, or use the buttons. "
                  "Drag inside the zone to change the order. A zone holds 80 channels; removing one from a zone doesn't "
                  "delete it.").grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.za_tree.bind("<Double-1>", lambda e: self.za_tree.identify_row(e.y) and self.zone_add_sel())
        self.zm_tree.bind("<Double-1>", lambda e: self.zm_tree.identify_row(e.y) and self.zone_remove())
        self._drag = None
        for t in (self.za_tree, self.zm_tree):
            t.bind("<ButtonPress-1>", self._drag_press)
            t.bind("<B1-Motion>", self._drag_move)
            t.bind("<ButtonRelease-1>", self._drag_drop)

    def _drag_press(self, e):
        t, row = e.widget, e.widget.identify_row(e.y)
        self._drag = {"from": t, "row": row, "x": e.x, "y": e.y, "on": False} if row and \
            t.identify_region(e.x, e.y) == "cell" else None
        # a press on one of several selected rows keeps them all, so they can be dragged together
        if self._drag and row in t.selection() and len(t.selection()) > 1 and not e.state & 0x0005:
            t.focus_set()
            return "break"
        return None

    def _drag_move(self, e):
        d = self._drag
        if d and not d["on"] and abs(e.x - d["x"]) + abs(e.y - d["y"]) > 8:
            d["on"] = True
            if d["row"] not in d["from"].selection():
                d["from"].selection_set(d["row"])
            d["from"].configure(cursor="hand2")
        return "break" if d and d["on"] else None

    def _drag_drop(self, e):
        d, self._drag = self._drag, None
        if not d:
            return
        t = d["from"]
        t.configure(cursor="")
        if not d["on"]:
            if len(t.selection()) > 1 and not e.state & 0x0005:
                t.selection_set(d["row"])           # a plain click after all
            return
        over = self.winfo_containing(e.x_root, e.y_root)
        if over is self.zm_tree:
            row = over.identify_row(e.y_root - over.winfo_rooty())
            at = int(row) if row else None
            if t is self.za_tree:
                self.zone_add_sel(at)
            else:
                self.zone_reorder(at)
        elif over is self.za_tree and t is self.zm_tree:
            self.zone_remove()

    def _uids_tab(self):
        """Unit IDs: names for radio IDs (P25 / DMR callers), kept in data/radio_ids.csv (the console's list, which its
        "Name unit" adds to) and written to the radio's ID database, where the radio looks callers up"""
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Unit IDs")
        ttk.Label(tab, text="Names for radio (unit) IDs. The console names callers from this list. Kept in "
                            "data/radio_ids.csv.", wraplength=900, justify="left").pack(anchor="w")
        f, self.uid_tree = self._tree(tab, ("ID", "Name"), (100, 400), height=22)
        f.pack(fill="both", expand=True, pady=(4, 0))
        self._buttons(tab, [("Add…", self.uid_add), ("Edit…", self.uid_edit), ("Delete", self.uid_delete),
                            ("Import CSV…", self.uid_import), ("Export CSV…", self.uid_export)]
                      + ([("Write to radio", self.uid_write)] if UID_RADIO_WRITE else [])).pack(anchor="w")
        self.uid_count = tk.StringVar()
        ttk.Label(tab, textvariable=self.uid_count).pack(anchor="w")
        self.uids = self.uid_load()
        self.uid_show()

    # ── unit IDs ──
    def uid_path(self):
        return os.path.join(work_dir("data"), "radio_ids.csv")

    def uid_load(self):
        import csv
        out = {}
        try:
            for r in csv.DictReader(open(self.uid_path(), encoding="utf-8-sig")):
                try:
                    out[int(r["Radio ID"])] = r["Radio Name"].strip()
                except (KeyError, ValueError):
                    continue
        except OSError:
            pass
        return out

    def uid_save(self):
        import csv
        with open(self.uid_path(), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Radio Name", "Radio ID"])
            for uid, name in sorted(self.uids.items()):
                w.writerow([name, uid])
        self.uid_show()

    def uid_show(self):
        sel = self.uid_tree.selection()
        self.uid_tree.delete(*self.uid_tree.get_children())
        for uid, name in sorted(self.uids.items()):
            self.uid_tree.insert("", "end", iid=str(uid), values=(uid, name))
        if sel and self.uid_tree.exists(sel[0]):
            self.uid_tree.selection_set(sel[0])
            self.uid_tree.see(sel[0])
        self.uid_count.set(f"{len(self.uids)} unit IDs")

    def uid_add(self, uid=None):
        r = Form(self, "Unit ID", [("id", "Unit ID", "" if uid is None else str(uid), "str"),
                                   ("name", "Name (the radio shows 16 characters)",
                                    self.uids.get(uid, "") if uid is not None else "", "str")]).result
        if not r:
            return
        try:
            n = int(r["id"])
            if not 1 <= n <= 0xFFFFFF:
                raise ValueError("a unit ID is 1 to 16777215")
        except ValueError as e:
            messagebox.showerror("Unit ID", str(e), parent=self)
            return
        if uid is not None and uid != n:
            self.uids.pop(uid, None)
        self.uids[n] = r["name"].strip()
        self.uid_save()
        self.uid_tree.selection_set(str(n))
        self.uid_tree.see(str(n))

    def uid_edit(self):
        sel = self.uid_tree.selection()
        if len(sel) == 1:
            self.uid_add(int(sel[0]))

    def uid_delete(self):
        sel = self.uid_tree.selection()
        if sel and messagebox.askyesno("Unit IDs", f"Delete {len(sel)} unit ID(s)?", parent=self):
            for i in sel:
                self.uids.pop(int(i), None)
            self.uid_save()

    def uid_import(self):
        """A CSV with a radio ID column and a name column (the "Radio Name,Radio ID" list, RadioReference's unit ID
        exports, or anything with ID and name / alias / description headers): added, a known ID renamed"""
        p = filedialog.askopenfilename(parent=self, title="Unit IDs CSV", filetypes=[("CSV", "*.csv"), ("All files", "*.*")])
        if not p:
            return
        import csv
        rows = list(csv.DictReader(open(p, encoding="utf-8-sig", errors="replace")))
        if not rows:
            return
        keys = list(rows[0].keys())
        low = {k.lower().strip(): k for k in keys if k}
        idk = next((low[k] for k in low if k in ("radio id", "unit id", "id", "dec", "uid", "radio")), None)
        nk = next((low[k] for k in low if k in ("radio name", "name", "alpha tag", "alias", "description", "tag")), None)
        if idk is None or nk is None:
            messagebox.showerror("Unit IDs", "Not understood: want an ID column and a name column.\n\nColumns: "
                                 + ", ".join(keys), parent=self)
            return
        n = 0
        for r in rows:
            try:
                uid = int(str(r[idk]).strip())
            except ValueError:
                continue
            if 1 <= uid <= 0xFFFFFF and (r.get(nk) or "").strip():
                self.uids[uid] = r[nk].strip()
                n += 1
        self.uid_save()
        self.status.set(f"{n} unit IDs imported from {os.path.basename(p)}")

    def uid_export(self):
        p = filedialog.asksaveasfilename(parent=self, title="Export unit IDs", defaultextension=".csv",
                                         filetypes=[("CSV", "*.csv")])
        if p:
            import shutil
            shutil.copyfile(self.uid_path(), p)

    def uid_write(self):
        """The list into the radio's ID database (format C, iddb-compact.md): the blocks it changes are read into
        backup/ first, then written; read back and compared"""
        if not self.uids:
            return
        if not messagebox.askokcancel("Write unit IDs", f"Write {len(self.uids)} unit IDs to the radio's ID database on "
                                      f"{self.port_name()}?\n\nIt replaces the database there (a DMR ID list loaded "
                                      "before is overwritten). The blocks it changes are saved in the backup folder "
                                      "first.", parent=self):
            return
        recs = sorted(self.uids.items())

        def job():
            import cps_fast
            import iddb_write as W
            self.events.put(("status", "Connecting…"))
            link = cps_fast.open_link(self.port_name())
            info = link.info()
            blocks = W.encode_c(recs, flash_start=info["flash_start"])
            bpath = os.path.join(work_dir("backup"), f"iddb-before-{stamp()}.bin")
            self.events.put(("status", f"Backing up {len(blocks)} blocks…"))
            W.save(link, blocks, bpath)
            self.events.put(("status", "Writing the ID database…"))
            n = W.put(link, blocks)
            bad = W.differ(link, blocks)
            if bad:
                self.events.put(("error", "Unit IDs", f"{len(bad)} blocks differ after the write. The blocks from "
                                 f"before are in {bpath} (iddb_write.py restore)."))
                return
            self.events.put(("info", "Unit IDs", f"{len(recs)} unit IDs written ({n} blocks), read back and "
                             f"compared. Before: {bpath}"))
            self.events.put(("status", f"{len(recs)} unit IDs on the radio"))
        self.in_thread(job)

    # ── Voice (Open25): Channel Announce clips, imported or spoken, attached to channels ──
    def _voice_tab(self):
        try:
            import voice_pack as VP
        except Exception:       # noqa: BLE001 - no tab without it
            return
        self.VP = VP
        self.vlib = work_dir("voice")
        tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(tab, text="Voice")
        ttk.Label(tab, text="Channel Announce: the radio says a channel's own clip when you change to it (else "
                  "\"Channel n\"). Import a sound file (WAV, MP3, anything Windows plays; converted to 8 kHz) or type "
                  "words for Windows to speak, then attach the clip to one or more channels.",
                  wraplength=900, justify="left").pack(anchor="w")
        f, self.vtree = self._tree(tab, ("name", "secs", "channels"), (220, 60, 600), height=12)
        f.pack(fill="both", expand=True)
        self._buttons(tab, [("Import file…", self.voice_import), ("Speak text…", self.voice_speak),
                            ("Attach to channels…", self.voice_attach), ("Play", self.voice_play),
                            ("Rename", self.voice_rename), ("Say number on/off", self.voice_numbered),
                            ("Delete", self.voice_delete),
                            ("Check space", self.voice_space), ("Send to radio", self.voice_send)])
        f = ttk.Frame(tab)
        f.pack(anchor="w", pady=(6, 0))
        ttk.Label(f, text="Voice for the built-in words and spoken text:").pack(side="left")
        d = VP.lib_load(self.vlib)
        self.vvoice = tk.StringVar(value=d.get("voice", ""))
        try:
            names = VP.voices()
        except Exception:       # noqa: BLE001
            names = []
        ttk.Combobox(f, textvariable=self.vvoice, values=[""] + list(names), width=40).pack(side="left", padx=4)
        self.vhalf = tk.BooleanVar(value=bool(d.get("half")))
        ttk.Checkbutton(f, text="4 kHz pack: twice the room, a little muffled (firmware dev75 or later)",
                        variable=self.vhalf, command=lambda: self._vsave(self._vlib())).pack(side="left", padx=8)
        self.vspace = ttk.Label(tab, text="")
        self.vspace.pack(anchor="w", pady=(4, 0))
        self.voice_show()

    def _vlib(self):
        return self.VP.lib_load(self.vlib)

    def _vsave(self, d):
        d["voice"] = self.vvoice.get()
        d["half"] = bool(self.vhalf.get())
        self.VP.lib_save(self.vlib, d)
        self.voice_show()

    def _vkey(self, ch):
        return [ch.name, int(ch.rx_hz)]

    def _vreconcile(self, d):
        """Clips follow their channels: each attachment remembers the channel's name and frequency. A channel
        number that now holds something else is looked up by name + frequency elsewhere; when it is gone the
        attachment is parked as missing (not sent) until a matching channel comes back. -> changed"""
        if not self.cp:
            return False
        used = [c for c in self.cp.channels() if c.used]
        by_key = {(c.name, int(c.rx_hz)): c.n for c in used}
        live = {c.n: c for c in used}
        changed = False
        for c in d["clips"]:
            keys = c.setdefault("keys", {})
            out, missing = [], []
            for n in c.get("channels", []):
                n = int(n)
                k = keys.get(str(n))
                ch = live.get(n)
                if k is None and ch is not None:            # older library: learn the channel now
                    keys[str(n)] = self._vkey(ch)
                    changed = True
                    out.append(n)
                elif ch is not None and (ch.name == k[0] or int(ch.rx_hz) == int(k[1])):
                    if self._vkey(ch) != k:                 # renamed or retuned in place: still the same channel
                        keys[str(n)] = self._vkey(ch)
                        changed = True
                    out.append(n)
                elif k is not None and tuple(k) in by_key:  # moved to another slot
                    m = by_key[tuple(k)]
                    keys.pop(str(n), None)
                    keys[str(m)] = k
                    out.append(m)
                    changed = True
                else:
                    missing.append(k or [f"#{n}", 0])
                    keys.pop(str(n), None)
                    changed = True
            for k in c.get("missing", []):                   # a parked one that is back
                m = by_key.get(tuple(k))
                if m is not None:
                    out.append(m)
                    keys[str(m)] = list(k)
                    changed = True
                else:
                    missing.append(k)
            c["channels"] = sorted(set(out))
            c["missing"] = missing
        return changed

    def _vbuiltin(self, speak=False):
        return self.VP.builtin_bytes(self.vlib, self.vvoice.get() or None, 2, speak=speak)

    def voice_show(self):
        d = self._vlib()
        if self._vreconcile(d):
            d["voice"] = self.vvoice.get()
            d["half"] = bool(self.vhalf.get())
            self.VP.lib_save(self.vlib, d)
        self.vtree.delete(*self.vtree.get_children())
        for i, c in enumerate(d["clips"]):
            secs = self.VP.clip_bytes(self.vlib, c) / self.VP.RATE
            names = []
            for n in c.get("channels", []):
                ch = self.cp.channel(int(n)) if self.cp else None
                names.append(ch.name if ch is not None and ch.used else f"#{n}")
            names += [f"(missing: {k[0]})" for k in c.get("missing", [])]
            chans = ", ".join(names) or "(none)"
            if c.get("numbered"):
                chans = "(+ the number in the name) " + chans
            self.vtree.insert("", "end", iid=str(i), values=(c["name"], f"{secs:.2f}", chans))
        b = self._vbuiltin()
        used, cap, probs = self.VP.lib_usage(self.vlib, d, b)
        if b is None:
            txt = (f"Clips attached: {(used) / self.VP.RATE:.1f} s, plus the built-in words (sized at the first Send, "
                   f"or press Check space). The radio holds {cap / self.VP.RATE:.1f} s.")
            colour = ""
        else:
            pct = 100 * used / cap
            txt = (("4 kHz pack. " if d.get("half") else "") + f"Speech space: {used / self.VP.RATE:.1f} s of {cap / self.VP.RATE:.1f} s used ({pct:.0f} %): "
                   f"built-in words {b / self.VP.RATE:.1f} s, clips {(used - b) / self.VP.RATE:.1f} s, "
                   f"{max(0, cap - used) / self.VP.RATE:.1f} s free.")
            colour = "red" if used > cap else "#c07000" if pct >= 90 else "dark green"
        if probs:
            txt += "\n" + "\n".join("⚠ " + p for p in probs)
            colour = "red"
        self.vspace.config(text=txt, foreground=colour)

    def voice_numbered(self):
        """One clip for a run of numbered channels: the radio says the clip, then the number the channel's name ends
        in ("Fireground" + "eight" for FG 08). Firmware dev76 or later; older firmware says "Channel n" there"""
        sel = self.vtree.selection()
        if not sel:
            messagebox.showinfo("Voice", "Pick a clip first.", parent=self)
            return
        d = self._vlib()
        for s in sel:
            c = d["clips"][int(s)]
            c["numbered"] = not c.get("numbered")
        self._vsave(d)

    def voice_space(self):
        """Speaks the built-in words once (a few seconds) so the meter is exact"""
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self._vbuiltin(speak=True)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("Voice", f"Windows couldn't speak the built-in words: {e}", parent=self)
        finally:
            self.config(cursor="")
        self.voice_show()

    def _vfits(self, d, what):
        """False (and says why) when d would not fit the radio"""
        b = self._vbuiltin()
        if b is None:
            try:
                b = self._vbuiltin(speak=True)
            except Exception:       # noqa: BLE001 - fall back to an estimate
                b = 15 * self.VP.RATE
        used, cap, probs = self.VP.lib_usage(self.vlib, d, b)
        hard = [p for p in probs if "both" not in p]
        if hard:
            messagebox.showerror("Voice", f"{what} wouldn't fit the radio:\n" + "\n".join(hard) +
                                 f"\n\nUsed {used / self.VP.RATE:.1f} s of {cap / self.VP.RATE:.1f} s.", parent=self)
            return False
        return True

    def _vsel(self):
        s = self.vtree.selection()
        return int(s[0]) if s else None

    def _vadd(self, name, a):
        a, cut = self.VP.prepare_ex(a)
        if len(a) == 0:
            messagebox.showerror("Voice", "That clip is silent.", parent=self)
            return
        if cut > 0 and not messagebox.askyesno(
                "Voice", f"\"{name}\" is {self.VP.MAX_CLIP_S + cut:.1f} s after trimming the silence; a clip can be "
                f"{self.VP.MAX_CLIP_S:.0f} s, so the last {cut:.1f} s would be cut off.\n\nKeep the first "
                f"{self.VP.MAX_CLIP_S:.0f} s?", parent=self):
            return
        d = self._vlib()
        fn = f"clip{len(d['clips'])}_{stamp()}.wav"
        self.VP.save_wav8k(a, os.path.join(self.vlib, fn))
        d["clips"].append({"name": name, "file": fn, "secs": round(len(a) / self.VP.RATE, 2), "samples": len(a),
                           "channels": [], "keys": {}})
        b = self._vbuiltin()
        if b is not None:
            used, cap, _ = self.VP.lib_usage(self.vlib, d, b)
            if used + len(a) > cap:
                messagebox.showwarning("Voice", f"Saved \"{name}\" ({len(a) / self.VP.RATE:.1f} s), but there is only "
                                       f"{max(0, cap - used) / self.VP.RATE:.1f} s free: it can't be attached until you "
                                       "shorten or detach other clips.", parent=self)
        self._vsave(d)
        self.vtree.selection_set(str(len(d["clips"]) - 1))
        self.voice_attach()

    def voice_import(self):
        path = filedialog.askopenfilename(parent=self, title="Sound file",
                                          filetypes=[("Sound", "*.wav *.mp3 *.m4a *.wma *.ogg *.flac"), ("All", "*.*")])
        if not path:
            return
        try:
            a = self.VP.load_audio(path)
        except Exception as e:      # noqa: BLE001 - shown
            messagebox.showerror("Voice", f"Couldn't read {path}: {e}", parent=self)
            return
        self._vadd(os.path.splitext(os.path.basename(path))[0], a)

    def voice_speak(self):
        t = simpledialog.askstring("Speak text", "Words for the clip (e.g. \"Fire ground two\"):", parent=self)
        if not t or not t.strip():
            return
        try:
            p = self.VP.speak_texts([t.strip()], self.vvoice.get() or None)[0]
            a = self.VP.load_audio(p)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("Voice", f"Windows couldn't speak it: {e}", parent=self)
            return
        self._vadd(t.strip(), a)

    def voice_attach(self):
        i = self._vsel()
        if i is None or not self.cp:
            return
        d = self._vlib()
        have = set(int(n) for n in d["clips"][i].get("channels", []))
        owner = {}
        for j, c in enumerate(d["clips"]):
            if j != i:
                for n in c.get("channels", []):
                    owner[int(n)] = c["name"]
        rows = [(c.n, c.name, f"{c.rx_hz / 1e6:.5f}", owner.get(c.n, "")) for c in self.cp.channels() if c.used]
        w = tk.Toplevel(self)
        w.title(f"Channels for \"{d['clips'][i]['name']}\"")
        w.transient(self)
        ttk.Label(w, text="Tick the channels that say this clip (Ctrl / Shift click for several):").pack(anchor="w", padx=6)
        t = ttk.Treeview(w, columns=("n", "name", "mhz", "clip"), show="headings", height=20, selectmode="extended")
        for c, wd in (("n", 50), ("name", 220), ("mhz", 100), ("clip", 180)):
            t.heading(c, text=c)
            t.column(c, width=wd)
        for r in rows:
            t.insert("", "end", iid=str(r[0]), values=r)
        t.selection_set([str(n) for n in have if t.exists(str(n))])
        t.pack(fill="both", expand=True, padx=6, pady=4)

        t.heading("clip", text="has clip")

        def ok():
            pick = sorted(int(x) for x in t.selection())
            taken = [n for n in pick if n in owner]
            if taken:
                names = ", ".join(f"{self.cp.channel(n).name} ({owner[n]})" for n in taken[:8]) + \
                    (" …" if len(taken) > 8 else "")
                if not messagebox.askyesno("Voice", f"{len(taken)} of these channels already have a clip: {names}.\n\n"
                                           "Move them to this clip?", parent=w):
                    return
                for j, c in enumerate(d["clips"]):
                    if j != i:
                        c["channels"] = [n for n in c.get("channels", []) if int(n) not in taken]
            new = dict(d, clips=[dict(c) for c in d["clips"]])
            new["clips"][i]["channels"] = pick
            if pick and not self._vfits(new, f"\"{d['clips'][i]['name']}\" on {len(pick)} channel(s)"):
                return
            d["clips"][i]["channels"] = pick
            keys = d["clips"][i].setdefault("keys", {})
            d["clips"][i]["keys"] = {str(n): keys.get(str(n)) or self._vkey(self.cp.channel(n)) for n in pick}
            self._vsave(d)
            w.destroy()
        b = ttk.Frame(w)
        b.pack(pady=4)
        ttk.Button(b, text="OK", command=ok).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=w.destroy).pack(side="left")
        w.grab_set()

    def voice_play(self):
        i = self._vsel()
        if i is None:
            return
        try:
            import winsound
            winsound.PlaySound(os.path.join(self.vlib, self._vlib()["clips"][i]["file"]),
                               winsound.SND_FILENAME | winsound.SND_ASYNC)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("Voice", str(e), parent=self)

    def voice_rename(self):
        i = self._vsel()
        if i is None:
            return
        d = self._vlib()
        t = simpledialog.askstring("Rename", "Name:", initialvalue=d["clips"][i]["name"], parent=self)
        if t:
            d["clips"][i]["name"] = t
            self._vsave(d)

    def voice_delete(self):
        i = self._vsel()
        if i is None or not messagebox.askyesno("Voice", "Delete this clip?", parent=self):
            return
        d = self._vlib()
        c = d["clips"].pop(i)
        try:
            os.remove(os.path.join(self.vlib, c["file"]))
        except OSError:
            pass
        self._vsave(d)

    def voice_send(self):
        """Builds the pack (built-in words + attached clips) and writes it to the radio (receive only: nothing sent
        on air)"""
        d = self._vlib()
        self._vsave(d)
        _, _, probs = self.VP.lib_usage(self.vlib, self._vlib(), self._vbuiltin())
        dups = [p for p in probs if "both" in p]
        if dups and not messagebox.askyesno("Voice", "\n".join(dups) + "\n\nSend anyway?", parent=self):
            return
        out = os.path.join(self.vlib, "voice_pack.bin")
        voice = self.vvoice.get() or None
        try:
            self.VP.make(out, voice=voice, rate=2, library=self.vlib, log=lambda m: None)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("Voice", str(e), parent=self)
            return
        port = self.port_name()

        def job():
            self.events.put(("status", "Sending the voice pack…"))
            self.VP.send(port, out, log=lambda m: self.events.put(("status", m)), progress=lambda i, n: None)
            self.events.put(("status", "Voice pack sent: the radio checks it in a few seconds."))
        self.in_thread(job)

    def _keys_tab(self):
        """Side keys (dev25 editor): what SK1 / SK2 (and the arrow keys P1 / P2, on Home) do on a press and a long
        press. Kept in the codeplug (quick-key slots); the radio's Settings > Keys edits the same thing"""
        tab = ttk.Frame(self.nb, padding=10)
        self.nb.add(tab, text="Side keys")
        ttk.Label(tab, text="What each key does. SK1 is the side key just below PTT, SK2 the one below it; P1 / P2 "
                            "are the left / right arrows, which act on the Home screen only.\n"
                            "Lock out TG and Hold TG act on the trunked call followed now (or last). Changes go to "
                            "the radio with Write to radio.", wraplength=760, justify="left").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        ttk.Label(tab, text="Press").grid(row=1, column=1, sticky="w")
        ttk.Label(tab, text="Long press").grid(row=1, column=2, sticky="w")
        self.key_vars = {}
        for i, role in enumerate(M.KEY_ROLES):
            ttk.Label(tab, text=role).grid(row=2 + i, column=0, sticky="w", padx=(0, 12), pady=3)
            pv, hv = tk.StringVar(), tk.StringVar()
            press = [n for k, n in M.KEY_FNS.items() if not (i >= 2 and k in M.KEY_NOT_HOME)]
            hold = [n for k, n in M.KEY_FNS.items() if k not in M.KEY_PRESS_ONLY and not (i >= 2 and k in M.KEY_NOT_HOME)]
            for col, var, vals in ((1, pv, press), (2, hv, hold)):
                cb = ttk.Combobox(tab, textvariable=var, values=vals, state="readonly", width=20)
                cb.grid(row=2 + i, column=col, sticky="w", padx=4, pady=3)
                cb.bind("<<ComboboxSelected>>", lambda e, r=role: self.key_changed(r))
            self.key_vars[role] = (pv, hv)
        # Quick jumps (dev53): a side key set to Quick jump n goes to this zone and channel
        qj = ttk.LabelFrame(tab, text="Quick jumps (a side key set to Quick jump n goes to this zone and channel)",
                            padding=6)
        qj.grid(row=7, column=0, columnspan=3, sticky="we", pady=(14, 0))
        self.jump_vars = []
        for i in range(4):
            ttk.Label(qj, text=f"Quick jump {i + 1}").grid(row=i, column=0, sticky="w", padx=(0, 8), pady=2)
            zv, cv = tk.StringVar(), tk.StringVar()
            zc = ttk.Combobox(qj, textvariable=zv, state="readonly", width=28)
            cc = ttk.Combobox(qj, textvariable=cv, state="readonly", width=28)
            zc.grid(row=i, column=1, padx=4)
            cc.grid(row=i, column=2, padx=4)
            zc.bind("<<ComboboxSelected>>", lambda e, n=i: self.jump_zone(n))
            cc.bind("<<ComboboxSelected>>", lambda e, n=i: self.jump_set(n))
            ttk.Button(qj, text="Clear", command=lambda n=i: self.jump_clear(n)).grid(row=i, column=3, padx=4)
            self.jump_vars.append((zv, cv, zc, cc))

    def _jump_zone_names(self):
        return [f"{z}: {name}" for z, name, _ in self.cp.zones()] if self.cp is not None else []

    def _jump_channels(self, slot):
        mem = next((m for z, _, m in self.cp.zones() if z == slot), [])
        return [f"{p + 1}: {self.cp.channel(n).name}" for p, n in enumerate(mem)]

    def show_jumps(self):
        jumps = self.cp.quick_jumps() if self.cp is not None else [None] * 4
        names = self._jump_zone_names()
        for (zv, cv, zc, cc), j in zip(getattr(self, "jump_vars", []), jumps):
            zc["values"] = names
            if j is None:
                zv.set("")
                cv.set("")
                cc["values"] = []
                continue
            zone = next((nm for nm in names if nm.split(":")[0] == str(j[0])), "")
            zv.set(zone)
            chans = self._jump_channels(j[0]) if zone else []
            cc["values"] = chans
            cv.set(chans[j[1]] if j[1] < len(chans) else "")

    def jump_zone(self, n):
        zv, cv, zc, cc = self.jump_vars[n]
        if self.cp is None or not zv.get():
            return
        cc["values"] = self._jump_channels(int(zv.get().split(":")[0]))
        cv.set("")

    def jump_set(self, n):
        zv, cv, zc, cc = self.jump_vars[n]
        if self.cp is None or not zv.get() or not cv.get():
            return
        self.cp.set_quick_jump(n, int(zv.get().split(":")[0]), int(cv.get().split(":")[0]) - 1)
        self.status.set(f"Quick jump {n + 1}: {zv.get()} / {cv.get()} (Write to radio to keep it)")

    def jump_clear(self, n):
        if self.cp is not None:
            self.cp.set_quick_jump(n, None)
        self.show_jumps()

    def show_keys(self):
        cp = self.cp
        for role, (pv, hv) in getattr(self, "key_vars", {}).items():
            p, h = cp.side_keys()[role] if cp is not None else (0, 0)
            pv.set(M.KEY_FNS.get(p, f"function {p}"))
            hv.set(M.KEY_FNS.get(h, f"function {h}"))
        self.show_jumps()

    def key_changed(self, role):
        if self.cp is None:
            self.show_keys()
            return
        by_name = {n: k for k, n in M.KEY_FNS.items()}
        pv, hv = self.key_vars[role]
        try:
            self.cp.set_side_key(role, by_name[pv.get()], by_name[hv.get()])
            self.dirty = True
        except ValueError as e:
            messagebox.showerror("Side keys", str(e), parent=self)
        self.show_keys()

    # ── refresh ──
    def refresh(self):
        cp = self.cp
        self.show_keys()
        self.show_all_channels()
        self._zone_keep = self.zone_tree.selection()
        for t in (self.ch_tree, self.zone_tree):
            t.delete(*t.get_children())
        if cp is None:
            for t in (self.tg_tree, self.rl_tree, self.rm_tree):
                t.delete(*t.get_children())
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
        sel_z = getattr(self, "_zone_keep", ())
        for z, name, members in zones:
            self.zone_tree.insert("", "end", iid=str(z), values=(z, name, len(members)))
        if sel_z and self.zone_tree.exists(sel_z[0]):
            self.zone_tree.selection_set(sel_z[0])
        self.show_zone()
        # talk groups, with what uses them
        used = {}
        chans = cp.channels()
        for c in chans:
            if c.contact:
                used.setdefault(c.contact, []).append(f"ch {c.n}")
        for n, (name, members) in lists.items():
            for m in members:
                used.setdefault(m, []).append(f"list {name}")
        sel_tg = set(self.tg_tree.selection())
        self.tg_tree.delete(*self.tg_tree.get_children())
        for i, (name, ident, t) in sorted(contacts.items()):
            self.tg_tree.insert("", "end", iid=str(i), values=(i, name, ident, TYPES.get(t, t),
                                                                ", ".join(used.get(i, []))))
        self.tg_tree.selection_set([i for i in sel_tg if self.tg_tree.exists(i)])
        sel_l = self.rl_tree.selection()
        self.rl_tree.delete(*self.rl_tree.get_children())
        for n, (name, members) in sorted(lists.items()):
            on = [str(c.n) for c in chans if c.rx_list == n]
            self.rl_tree.insert("", "end", iid=str(n), values=(n, name, len(members), ", ".join(on)))
        if sel_l and self.rl_tree.exists(sel_l[0]):
            self.rl_tree.selection_set(sel_l[0])
        self.show_list()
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
        t3 = s.t3_fields()
        self.sv["name"].set(s.name)
        if t3:
            for k in ("wacn", "sysid", "nac", "hold"):
                self.sv[k].set("")
            self.sv["roam"].set(str(t3[5]))
            nt = sum(1 for t in self.cp.t3_table(n) if t[0])
            self.status.set(f"DMR Tier III system, color code {t3[3]}: identity learned from the control channel, "
                            f"every talk group's grant followed, listen only. LCN table: "
                            + (f"{nt} channels (LCN table…)." if nt else "none (LCN table… to add one)."))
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
        if getattr(self, "vtree", None) is not None:
            self.voice_show()       # clips follow channels moved, renamed or deleted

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

    def new_t3_system(self):
        if not self.need():
            return
        r = Form(self, "New DMR trunked system (Tier III)", [
            ("name", "Name", "", "str"), ("cc", "Color code of the control channel (0-15)", "1", "str"),
            ("ccs", "Control channels (MHz, one per line or comma separated)", "", "text")],
            note="DMR Tier III (ETSI) trunking, listen only: the radio learns the system's identity from the first "
                 "control channel it hears and follows every talk group's grant. It hunts the first 4; Capacity Max "
                 "needs the site's LCN table too (LCN table…). Motorola "
                 "Connect Plus is not Tier III and is not followed.").result
        if not r:
            return
        try:
            freqs = [M.parse_mhz(x) for x in re.split(r"[\s,;]+", r["ccs"]) if x.strip()]
            cc = int(r["cc"] or 1)
            n = self.cp.new_t3_system(r["name"].strip()[:16] or "DMR system", cc)
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("New DMR system", str(e), parent=self)
            return
        self.cp.replace(n, M.CLS_CHANNEL, [M.Entry.t3_channel(n, f, control=True) for f in freqs[:M.T3_TABLE_MAX]], True)
        self.refresh()
        self.sys_list.selection_clear(0, "end")
        self.sys_list.selection_set(self.sys_ids.index(n))
        self.show_system()
        if messagebox.askyesno("New DMR system", "Add a channel for this system now? (A system needs a channel to be "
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

    def _cc_entry(self, n, rx, tx=0, group=0):
        """A control channel entry in system n's shape: Tier III's carries a color code (the system's)"""
        if self.cp.systems[n].type == M.KIND_DMR_TRUNK:
            return M.Entry.t3_channel(n, rx, tx, control=True)
        return M.Entry.control(n, rx, tx, 0, group)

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
            self.cp.replace(n, M.CLS_CHANNEL, self._ccs() + [self._cc_entry(n, v[0], v[1], v[2])], True)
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
        new = old + [self._cc_entry(n, f) for f in dict.fromkeys(freqs) if f not in have]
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
        return [f"{n}: {s.name}" + (" (DMR)" if s.type == M.KIND_DMR_TRUNK else "")
                for n, s in sorted(self.cp.systems.items()) if s.type in (M.KIND_P25_TRUNK, M.KIND_DMR_TRUNK)]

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
            sysn = int(r["sys"].split(":")[0])
            if self.cp.systems[sysn].type == M.KIND_DMR_TRUNK:
                n = self.cp.add_t3_channel(r["name"].strip()[:16], sysn, z)     # follows what the system's options say
            else:
                n = self.cp.add_trunk_channel(r["name"].strip()[:16], sysn, contact, z, r["follow"])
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

    def edit_channel(self):
        """One channel's name and receive settings: frequency, FM bandwidth, a P25 channel's NAC, a DMR channel's
        color code and timeslot. A trunked channel's frequency comes from its system: only its name here"""
        sel = self.sel_channels()
        if len(sel) != 1:
            messagebox.showinfo("Edit", "Select one channel.", parent=self)
            return
        c = self.cp.channel(sel[0])
        k = c.kind
        fields = [("name", "Name (16 characters)", c.name, "str")]
        conv = k in (None, M.KIND_P25_CONV)
        if conv:
            fields.append(("mhz", "Receive MHz", M.mhz(c.rx_hz), "str"))
        if k is None and not c.dmr:
            fields.append(("bw", "Bandwidth", "25 kHz" if self.cp.channel_wide(c.n) else "12.5 kHz", "choice:12.5 kHz|25 kHz"))
        if k == M.KIND_P25_CONV:
            nac = self.cp.p25_nac(c.n)
            fields.append(("nac", "NAC (hex; F7E = any)", f"{nac:03X}", "str"))
        if k is None and c.dmr:
            cc, ts = self.cp.dmr_fields(c.n)
            fields += [("cc", "Color code (0-15)", str(cc), "str"), ("ts", "Timeslot", str(ts), "choice:1|2")]
        r = Form(self, f"Edit channel {c.n}", fields,
                 note=None if conv else "A trunked channel's frequencies come from its system (Trunked systems tab).").result
        if not r:
            return
        try:
            if "mhz" in r:
                hz = M.parse_mhz(r["mhz"])
                if hz != c.rx_hz:
                    self.cp.move_channel_freq(c.n, hz)
            if "bw" in r:
                self.cp.set_channel_wide(c.n, r["bw"] == "25 kHz")
            if "nac" in r:
                self.cp.set_p25_nac(c.n, int(r["nac"], 16))
            if "cc" in r:
                self.cp.set_dmr_fields(c.n, int(r["cc"]), int(r["ts"]))
            if r["name"].strip() and r["name"].strip()[:16] != c.name:
                self.cp.rename_channel(c.n, r["name"].strip()[:16])
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("Edit channel", str(e), parent=self)
        self.changed()

    def new_conv(self, mode):
        """A new receive-only conventional channel: FM, P25 (any NAC unless given) or DMR"""
        if not self.need():
            return
        fields = [("name", "Name (16 characters)", "", "str"), ("mhz", "Receive MHz", "", "str")]
        if mode == "FM":
            fields.append(("bw", "Bandwidth", "12.5 kHz", "choice:12.5 kHz|25 kHz"))
        if mode == "P25":
            fields.append(("nac", "NAC (hex; F7E = any)", "F7E", "str"))
        if mode == "DMR":
            fields += [("cc", "Color code (0-15)", "1", "str"), ("ts", "Timeslot", "1", "choice:1|2")]
        fields.append(("zone", "Add to zone", "", "choice:" + "|".join(self.zone_choices())))
        r = Form(self, f"New {mode} channel", fields, note="Receive only.").result
        if not r:
            return
        try:
            name, hz = r["name"].strip()[:16] or f"{mode} {r['mhz']}", M.parse_mhz(r["mhz"])
            zone = self._zone_pick(r["zone"]) if r.get("zone") else None
            if mode == "FM":
                n = self.cp.add_fm_channel(name, hz, wide=r["bw"] == "25 kHz", zone=zone)
            elif mode == "P25":
                n = self.cp.add_p25_channel(name, hz, int(r["nac"] or "F7E", 16), zone=zone)
            else:
                n = self.cp.add_dmr_channel(name, hz, cc=int(r["cc"]), ts=int(r["ts"]), zone=zone)
            self.status.set(f"Channel {n} added.")
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror(f"New {mode} channel", str(e), parent=self)
        self.changed()

    # ── boot screen ──
    def show_help(self):
        """F1: the help page at the codeplug editor's section (tools/help_open.py)"""
        try:
            import help_open
            if help_open.open_help(os.environ.get("OPEN25_HOME") or None, "6-the-codeplug-editor"):
                return
        except Exception:                   # noqa: BLE001
            pass
        messagebox.showinfo("Help", "The help page is not in this copy: see docs/help/HELP.md in the source.",
                            parent=self)

    def boot_screen(self):
        """The picture the radio shows at power-on (dev53): a PNG or GIF cut to three colors, previewed, kept in the
        codeplug until Write to radio"""
        if not self.need():
            return
        import boot_picture as B
        win = tk.Toplevel(self)
        win.title("Boot screen")
        win.transient(self)
        ttk.Label(win, text="A PNG or GIF with flat colors works best. It is cut to three colors; black and transparent "
                            "parts show the screen's background. Needs firmware dev53.", wraplength=330,
                  padding=8).pack()
        cv = tk.Canvas(win, width=300, height=300, bg="black", highlightthickness=0)
        cv.pack(padx=10)
        state = tk.StringVar()
        ttk.Label(win, textvariable=state, padding=4, wraplength=330).pack()

        def show():
            cv.delete("all")
            v = self.cp.kv_get(M.KEY_BOOT)
            if not v:
                state.set("No picture: the radio shows its built-in mark.")
                return
            idx, cols = B.decode(v)
            h, w = idx.shape
            hexes = ["#%02x%02x%02x" % c for c in cols]
            x0, y0 = 150 - w, 150 - h
            for y in range(h):
                for x in range(w):
                    if idx[y, x]:
                        cv.create_rectangle(x0 + 2 * x, y0 + 2 * y, x0 + 2 * x + 2, y0 + 2 * y + 2, width=0,
                                            fill=hexes[idx[y, x] - 1])
            state.set(f"{w} x {h}, {len(v)} bytes. Write to radio to keep it.")

        def choose():
            p = filedialog.askopenfilename(parent=win, title="Boot picture", filetypes=[("Pictures", "*.png *.gif")])
            if not p:
                return
            old = self.cp.kv_get(M.KEY_BOOT)
            try:
                import numpy as np
                im = tk.PhotoImage(master=win, file=p)
                f = max(1, max(im.width(), im.height()) // 280)
                im = im.subsample(f)
                a = np.zeros((im.height(), im.width(), 4), np.uint8)
                for y in range(im.height()):
                    for x in range(im.width()):
                        a[y, x] = (*im.get(x, y), 0 if im.transparency_get(x, y) else 255)
                self.cp.kv_set(M.KEY_BOOT, B.convert(a))
                u = self.cp.usage()
                if not u["ok"]:
                    raise ValueError(u["error"])
            except (tk.TclError, ValueError) as e:
                self.cp.kv_set(M.KEY_BOOT, old)
                messagebox.showerror("Boot screen", str(e), parent=win)
            show()
            self.show_space()

        def clear():
            self.cp.kv_set(M.KEY_BOOT, None)
            show()
            self.show_space()
        b = ttk.Frame(win, padding=8)
        b.pack()
        for text, fn in (("Choose picture…", choose), ("Built-in mark", clear), ("Close", win.destroy)):
            ttk.Button(b, text=text, command=fn).pack(side="left", padx=3)
        show()

    # ── import / export ──
    def import_open25_csv(self):
        if not self.need():
            return
        p = filedialog.askopenfilename(parent=self, title="Open25 CSV", filetypes=[("CSV", "*.csv"), ("All files", "*.*")])
        if not p:
            return
        import open25_csv as O
        made, skipped = O.import_(self.cp, p, log=lambda t: None)
        self.changed()
        self._import_report("Open25 CSV", made, [f"{t} {n}: {why}" for t, n, why in skipped])

    def export_open25_csv(self):
        if not self.need():
            return
        p = filedialog.asksaveasfilename(parent=self, title="Export Open25 CSV", defaultextension=".csv",
                                         filetypes=[("CSV", "*.csv")])
        if p:
            import open25_csv as O
            n = O.export(self.cp, p)
            self.status.set(f"{n} rows written to {p}")

    def import_proscan(self):
        if not self.need():
            return
        p = filedialog.askopenfilename(parent=self, title="ProScan export (File > Export)",
                                       filetypes=[("ProScan export", "*.csv *.txt"), ("All files", "*.*")])
        if not p:
            return
        prefix = simpledialog.askstring("ProScan import", "Zone name prefix (optional, e.g. 'WA ')", parent=self) or ""
        import import_proscan as P
        made, skipped = P.apply(self.cp, P.parse(p), prefix, am_ok=AM_OK, log=lambda t: None)
        self.changed()
        self._import_report("ProScan", made, [f"{f} / {l} {hz / 1e6:.4f}: {why}" for f, l, hz, why in skipped])

    def import_motorola(self):
        messagebox.showinfo("Motorola CPS export", "Not yet: Motorola CPS's CSV export has its own layout. Send a "
                            "sample export (no keys or private IDs) and the import will be added.", parent=self)

    def _import_report(self, what, made, left):
        text = ", ".join(f"{v} {k}" for k, v in made.items() if v) or "nothing new"
        nl = chr(10)
        if left:
            text += nl * 2 + f"Left out ({len(left)}):" + nl + nl.join(left[:25]) + (nl + "…" if len(left) > 25 else "")
        u = self.cp.usage()
        if not u["ok"]:
            text += nl * 2 + "The codeplug no longer fits: " + u["error"] + ". Delete some of what came in before writing."
        messagebox.showinfo(f"{what} import", "Added: " + text + nl * 2 + "Nothing is on the radio until Write to radio.",
                            parent=self)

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
        if self.cp.systems[n].type == M.KIND_DMR_TRUNK:
            for c in sel:
                self.cp.make_trunked(c, n, False)
                self.cp._tag(c, M.KIND_DMR_TRUNK, n, 0, [])
                t3 = self.cp.systems[n].t3_fields()
                self.cp.img[self.cp.channel(c).addr + 0x2C] = t3[3]
            self.changed()
            return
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

    def cur_zone(self):
        sel = self.zone_tree.selection() if self.cp is not None else ()
        return int(sel[0]) if sel else None

    def zone_members(self, slot):
        return next((mem for z, _, mem in self.cp.zones() if z == slot), [])

    def _ch_row(self, c):
        return c.name, c.mode_text(), M.mhz(c.rx_hz), "" if c.rx_only else "TX"

    def show_all_channels(self):
        """The left box: every channel the Find text matches"""
        t = self.za_tree
        keep, top = t.selection(), t.yview()[0]
        t.delete(*t.get_children())
        if self.cp is None:
            return
        words = self.za_find.get().lower().split()
        for c in self.cp.channels():
            if not c.used:
                continue
            vals = (c.n, *self._ch_row(c))
            text = " ".join(map(str, vals)).lower()
            if all(w in text for w in words):
                t.insert("", "end", iid=str(c.n), values=vals)
        t.selection_set([i for i in keep if t.exists(i)])
        t.yview_moveto(top)

    def show_zone(self):
        top = self.zm_tree.yview()[0]
        self.zm_tree.delete(*self.zm_tree.get_children())
        z = self.cur_zone()
        if z is None:
            self.zm_box.configure(text="Zone (pick one on the left)")
            return
        mem = self.zone_members(z)
        for i, n in enumerate(mem):
            self.zm_tree.insert("", "end", iid=str(i), values=(n, *self._ch_row(self.cp.channel(n))))
        self.zm_tree.yview_moveto(top)
        name = next((n for s, n, _ in self.cp.zones() if s == z), "")
        self.zm_box.configure(text=f"{name}: {len(mem)} of 80 channels")

    def _zone_put(self, z, mem, select=()):
        """The zone's channels, then select (channel numbers) in the right box"""
        try:
            self.cp.zone_set(z, mem)
        except M.CodeplugError as e:
            messagebox.showerror("Zone", str(e), parent=self)
            return
        self.changed()
        self.show_zone()                # now, not at the zone list's select event
        rows = [str(i) for i, n in enumerate(self.zone_members(z)) if n in select]
        self._zm_want = rows
        self.after_idle(self._zm_select)

    def _zm_select(self):
        rows = [i for i in self._zm_want if self.zm_tree.exists(i)]
        self.zm_tree.selection_set(rows)
        if rows:
            self.zm_tree.see(rows[-1])
            self.zm_tree.see(rows[0])

    def rename_zone(self):
        z = self.cur_zone()
        if z is None:
            return
        old = next(n for s, n, _ in self.cp.zones() if s == z)
        name = simpledialog.askstring("Rename zone", "Zone name (16 characters)", initialvalue=old, parent=self)
        if name and name.strip():
            self.cp.zone_rename(z, name.strip()[:16])
            self.changed()

    def delete_zone(self):
        z = self.cur_zone()
        if z is None:
            return
        name = next(n for s, n, _ in self.cp.zones() if s == z)
        if messagebox.askyesno("Delete zone", f"Delete zone {name}? Its channels are kept.", parent=self):
            try:
                self.cp.zone_delete(z)
            except M.CodeplugError as e:
                messagebox.showerror("Zone", str(e), parent=self)
            self.changed()

    def zone_add_sel(self, at=None):
        """The left box's selected channels into the zone, before row at (None: at the end)"""
        if not self.need():
            return
        z = self.cur_zone()
        if z is None:
            messagebox.showinfo("Zone", "Pick the zone to edit on the left first.", parent=self)
            return
        mem = self.zone_members(z)
        sel = set(self.za_tree.selection())
        add = [int(i) for i in self.za_tree.get_children() if i in sel and int(i) not in mem]
        if not add:
            return
        at = len(mem) if at is None else at
        self._zone_put(z, mem[:at] + add + mem[at:], add)

    def _zone_rows(self):
        z = self.cur_zone()
        return z, sorted(int(i) for i in self.zm_tree.selection()) if z is not None else []

    def zone_remove(self):
        z, rows = self._zone_rows()
        if rows:
            self._zone_put(z, [n for i, n in enumerate(self.zone_members(z)) if i not in rows])

    def zone_move(self, d):
        z, rows = self._zone_rows()
        if not rows:
            return
        mem = self.zone_members(z)
        if not 0 <= (rows[0] if d < 0 else rows[-1]) + d < len(mem):
            return
        moved = [mem[i] for i in rows]
        for i in rows if d < 0 else reversed(rows):
            mem[i], mem[i + d] = mem[i + d], mem[i]
        self._zone_put(z, mem, moved)

    def zone_reorder(self, at):
        """The right box's selected channels dropped on row at (None: the end)"""
        z, rows = self._zone_rows()
        if not rows or at in rows:
            return
        mem = self.zone_members(z)
        moved = [mem[i] for i in rows]
        at = len(mem) if at is None else at + (1 if at > rows[0] else 0)
        before = [n for i, n in enumerate(mem) if i < at and i not in rows]
        after = [n for i, n in enumerate(mem) if i >= at and i not in rows]
        self._zone_put(z, before + moved + after, moved)

    # ── talk groups ──
    def sel_talkgroups(self):
        return [int(i) for i in self.tg_tree.selection()]

    def new_talkgroup(self):
        if not self.need():
            return
        r = Form(self, "New talk group", [("tg", "Talk group number", "", "str"),
                                          ("name", "Name (16 characters)", "", "str")]).result
        if not r:
            return
        try:
            tg = int(r["tg"])
            name = r["name"].strip()[:16] or f"TG {tg}"
            self.add_talkgroup(tg, name, rename=True)
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("Talk group", str(e), parent=self)
            return
        self.changed()

    def add_talkgroup(self, tg, name, rename=False):
        """The contact of group call tg (added if missing; renamed when rename, or when its name is only its number);
        its index"""
        tg = int(tg)
        if not 1 <= tg <= 0xFFFFFF:
            raise ValueError(f"{tg} is not a talk group number")
        name = (name or f"TG {tg}").strip()[:16]
        for i, (nm, ident, t) in self.cp.contacts().items():
            if ident == tg and t == 0:
                if nm != name and (rename or nm.strip() in (f"TG {tg}", f"TG{tg}", str(tg))):
                    self.cp.set_contact(i, name, tg)
                return i
        return self.cp.add_contact(name, tg)

    def edit_talkgroup(self):
        sel = self.sel_talkgroups()
        if len(sel) != 1:
            return
        name, ident, t = self.cp.contacts()[sel[0]]
        r = Form(self, "Talk group", [("tg", "Number", ident, "str"), ("name", "Name (16 characters)", name, "str")]
                 ).result
        if not r:
            return
        try:
            self.cp.set_contact(sel[0], r["name"].strip()[:16] or f"TG {int(r['tg'])}", int(r["tg"]))
        except (ValueError, M.CodeplugError) as e:
            messagebox.showerror("Talk group", str(e), parent=self)
            return
        self.changed()

    def delete_talkgroups(self):
        sel = self.sel_talkgroups()
        if not sel:
            return
        uses = sum(len(a) + len(b) for a, b in (self.cp.contact_refs(i) for i in sel))
        if not messagebox.askyesno("Delete", f"Delete {len(sel)} talk group(s)?" + (
                f"\n\nThey are used {uses} time(s): they come out of their RX group lists, and channels that talk "
                "to them get no talk group." if uses else ""), parent=self):
            return
        for i in sel:
            self.cp.delete_contact(i)
        self.changed()

    def pick_list(self, title, note=None):
        """An RX group list picked or made: its number, or None"""
        lists = self.cp.rx_lists()
        choices = [f"{n}: {name} ({len(m)})" for n, (name, m) in sorted(lists.items())] + ["(new list)"]
        r = Form(self, title, [("list", "RX group list", choices[0], "choice:" + "|".join(choices)),
                               ("name", "Name, for a new list", "", "str")], note=note).result
        if not r:
            return None
        if r["list"] == "(new list)":
            name = r["name"].strip()[:16]
            if not name:
                messagebox.showerror("RX group list", "Give the new list a name.", parent=self)
                return None
            return self.cp.add_rx_list(name, [])
        return int(r["list"].split(":")[0])

    def add_to_list(self, n, contacts):
        """Contacts added to list n (those already in it skipped), going on in new lists "<name> 2"... past 32;
        the lists written to"""
        name, members = self.cp.rx_lists()[n]
        new = [c for c in contacts if c not in members]
        out = [n]
        room = 32 - len(members)
        self.cp.set_rx_list(n, name, members + new[:room])
        new = new[room:]
        k = 2
        while new:
            out.append(self.cp.add_rx_list(f"{name[:13]} {k}", new[:32]))
            new = new[32:]
            k += 1
        return out

    def talkgroups_to_list(self):
        sel = self.sel_talkgroups()
        if not sel:
            return
        try:
            n = self.pick_list("Add to RX group list", f"{len(sel)} talk group(s) go into the list.")
            if n is None:
                return
            out = self.add_to_list(n, sel)
        except M.CodeplugError as e:
            messagebox.showerror("RX group list", str(e), parent=self)
            return
        self.changed()
        self.status.set(f"Added to list(s) {', '.join(map(str, out))}.")

    def import_csv(self):
        if not self.need():
            return
        path = filedialog.askopenfilename(parent=self, initialdir=work_dir("data"), title="RadioReference talk groups",
                                          filetypes=[("RadioReference export", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            rows = read_rr_csv(path)
        except (OSError, csv.Error) as e:
            messagebox.showerror("Import", str(e), parent=self)
            return
        if not rows:
            messagebox.showerror("Import", "No talk groups in that file (it needs a Decimal column).", parent=self)
            return
        self.import_rows(rows)

    def import_rows(self, rows):
        """[(tg, alpha tag, mode, category, description)]: picked ones into the codeplug (and an RX group list)"""
        have = {ident for _, ident, t in self.cp.contacts().values() if t == 0}
        table = [(tg, tag, mode, cat, desc + ("  (in the codeplug)" if tg in have else "")) for tg, tag, mode, cat, desc
                 in rows]
        picked = Picker(self, "Import talk groups", ("TG", "Alpha tag", "Mode", "Category", "Description"),
                        (70, 140, 50, 200, 380), table,
                        note="Pick the talk groups to add. Mode: D digital, E encrypted, T TDMA (Phase 2: heard only "
                             "from a channel's RX group list, not through Follow all). Each becomes a talk group named by its alpha tag (16 characters).",
                        hide=("Hide encrypted", lambda r: "E" in r[2])).result
        if not picked:
            return
        names = {tg: tag for tg, tag, *_ in rows}
        try:
            idx = [self.add_talkgroup(tg, names[tg] or f"TG {tg}") for tg in picked]
        except (ValueError, M.CodeplugError) as e:
            self.changed()
            messagebox.showerror("Import", f"Stopped: {e}", parent=self)
            return
        self.changed()
        msg = f"{len(idx)} talk group(s) in the codeplug."
        if messagebox.askyesno("Import", msg + "\n\nPut them in an RX group list too?", parent=self):
            try:
                n = self.pick_list("RX group list for the import")
                if n is not None:
                    out = self.add_to_list(n, idx)
                    msg += f" In list(s) {', '.join(map(str, out))}."
            except M.CodeplugError as e:
                messagebox.showerror("RX group list", str(e), parent=self)
            self.changed()
        self.nb.select(2)
        self.status.set(msg)

    # dev25: RadioReference download (rr_client.py): the user's own Premium account and the application key
    def rr_download(self):
        if not self.need():
            return
        import json
        cfg_path = os.path.join(work_dir(), "radioreference.json")     # user name and key only, never the password
        try:
            cfg = json.load(open(cfg_path, encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        d = RRDialog(self, cfg)
        if not d.result:
            return
        sid, user, pw, key, keep = d.result
        if keep:
            try:
                keep_key = cfg.get("app_key", "") if d.builtin else key     # the built-in key is never written out
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump({"username": user, "app_key": keep_key, "last_sid": sid}, f)
            except OSError:
                pass
        import rr_client as R
        self.status.set(f"RadioReference: system {sid} ...")
        self.update_idletasks()
        try:
            c = R.Client(user, pw, key)
            tgs, cats = c.talkgroups(sid), c.categories(sid)
            try:
                raw_sites = c.sites(sid)
                sites = R.site_rows(raw_sites)
            except R.RRError:
                raw_sites, sites = [], []
            try:
                details = c.system(sid)
            except R.RRError:
                details = {}
        except R.RRError as e:
            self.status.set("")
            messagebox.showerror("RadioReference", str(e), parent=self)
            return
        rows = R.tg_rows(tgs, cats)
        if not rows:
            messagebox.showerror("RadioReference", f"No talk groups for system {sid}.", parent=self)
            return
        data = work_dir("data")
        R.save_csv(os.path.join(data, f"trs_tg_{sid}.csv"), rows, R.TG_FIELDS)
        if sites:
            R.save_csv(os.path.join(data, f"trs_sites_{sid}.csv"), sites, R.SITE_FIELDS)
        self.status.set(f"RadioReference: {len(rows)} talk groups, {len(sites)} sites (saved in data/ for the console's "
                        f"names)")
        if sites:
            self.rr_sites = (sid, sites)
        self.rr_system(sid, details, raw_sites, len(sites))
        self.import_rows([(r["Decimal"], r["Alpha Tag"], r["Mode"], r["Category"], r["Description"]) for r in rows])

    # The downloaded system as a P25 trunked system: one with the same WACN and System ID gets the new control
    # channels added (its own kept, and its other settings), else a new one (encrypted calls skipped, site scan off)
    def rr_system(self, sid, details, raw_sites, nsites):
        import rr_client as R
        name, ids = R.system_info(details)
        ccs = R.control_freqs(raw_sites)
        if not ids and (R.is_dmr(details) or any(s["chans"] for s in R.lcn_sites(raw_sites))):
            self.rr_t3(sid, name, raw_sites)
            return
        if not ids or not ccs:
            if nsites:
                messagebox.showinfo("RadioReference", f"System {sid}: {nsites} site(s), but no P25 WACN / System ID "
                                    "or control channels to make a trunked system from. Trunked systems > the "
                                    "system's control channels can take a pasted list.", parent=self)
            return
        wacn, sysid = ids[0]
        cp = self.cp
        n = next((k for k, s in cp.systems.items() if s.type == M.KIND_P25_TRUNK and s.wacn == wacn and
                  s.sysid == sysid), None)
        have = {e.chan_fields()[1] for e in cp.control_channels(n)} if n is not None else set()
        add = [hz for hz in ccs if hz not in have]
        more = f" ({len(ids)} System IDs on RadioReference: the first is used)" if len(ids) > 1 else ""
        if n is not None:
            q = (f"The codeplug's system '{cp.systems[n].name}' is {name} (WACN {wacn:X}, System ID {sysid:X}){more}. "
                 f"Add its {len(add)} new control channel(s) from {nsites} site(s)?")
            if not add:
                self.status.set(f"RadioReference: system '{cp.systems[n].name}' already has all {len(ccs)} control "
                                f"channels.")
                return
        else:
            q = (f"Add the trunked system {name} (WACN {wacn:X}, System ID {sysid:X}){more} with {len(ccs)} control "
                 f"channel(s) from {nsites} site(s)? Channels for it are made in Channels.")
        if not messagebox.askyesno("RadioReference", q, parent=self):
            return
        if n is None:
            try:
                n = cp.new_system((name or f"RR {sid}")[:16])
            except M.CodeplugError as e:
                messagebox.showerror("RadioReference", str(e), parent=self)
                return
            cp.systems[n].wacn, cp.systems[n].sysid = wacn, sysid
        old = cp.control_channels(n)
        cp.replace(n, M.CLS_CHANNEL, old + [M.Entry.control(n, hz) for hz in add], True)
        self.changed()
        total = len(old) + len(add)
        self.status.set(f"RadioReference: system '{cp.systems[n].name}', {len(add)} control channels added, {total} in "
                        f"all" + (" (the radio hunts the first 64)." if total > 64 else "."))

    # A DMR trunked system (Capacity Max, Tier III) from RadioReference with its LCN table. Its grants
    # name an LCN with no frequency rule, so the radio follows only LCNs the table holds
    def rr_t3(self, sid, name, raw_sites):
        import rr_client as R
        sites = [s for s in R.lcn_sites(raw_sites) if s["chans"]]
        if not sites:
            messagebox.showinfo("RadioReference", f"System {sid} ({name}) is DMR trunked, but RadioReference lists no "
                                "LCNs for its sites. Trunked systems > LCN table… takes a pasted one.", parent=self)
            return
        rows = [(i, s["label"], len(s["chans"]), sum(1 for c in s["chans"] if c[2]), s["no_lcn"])
                for i, s in enumerate(sites)]
        picked = Picker(self, f"{name or sid}: sites for the LCN table", ("#", "Site", "Channels", "Control", "No LCN"),
                        (40, 320, 80, 70, 70), rows,
                        note=f"Pick the site(s) you listen to: the radio holds {M.T3_TABLE_MAX} channels per system "
                             f"and hunts the first {M.T3_CTRL_MAX} control channels. Sites with the same LCN for "
                             f"different frequencies don't mix: the first site picked wins.").result
        if not picked:
            return
        table = [c for i in picked for c in sites[i]["chans"]]
        self.t3_table_into(table, f"RadioReference {name or sid}, {len(picked)} site(s)")

    def t3_table_into(self, table, source, n=None):
        """The LCN table into DMR system n, or one the user picks (or a new one)"""
        cp = self.cp
        if n is None:
            dmr = [(k, s) for k, s in sorted(cp.systems.items()) if s.type == M.KIND_DMR_TRUNK]
            new = "New DMR system"
            opts = [f"{k}: {s.name}" for k, s in dmr] + [new]
            r = Form(self, "LCN table", [("sys", "Into system", opts[0], "choice:" + "|".join(opts)),
                                         ("fixed", "Turn the fixed channel plan off (recommended)", True, "bool")],
                     note=f"{source}: {len(table)} channels. The system's channels are replaced by this table; its "
                          "trunked channel and other settings stay.").result
            if not r:
                return
            if r["sys"] == new:
                try:
                    n = cp.new_t3_system(source.replace("RadioReference ", "")[:16])
                except M.CodeplugError as e:
                    messagebox.showerror("LCN table", str(e), parent=self)
                    return
            else:
                n = int(r["sys"].split(":")[0])
            fixed = r["fixed"]
        else:
            fixed = True
        try:
            wrote, dup, cut = cp.set_t3_table(n, table, fixed)
        except M.CodeplugError as e:
            messagebox.showerror("LCN table", str(e), parent=self)
            return
        self.changed()
        msg = f"System '{cp.systems[n].name}': {wrote} channels in its LCN table"
        if dup:
            msg += f"; {len(dup)} repeated LCN(s) skipped ({', '.join(map(str, sorted(set(dup))[:8]))})"
        if cut:
            msg += f"; {cut} past the radio's {M.T3_TABLE_MAX} left out"
        ctrls = sum(1 for t in cp.t3_table(n) if t[4])
        if ctrls > M.T3_CTRL_MAX:
            msg += f"; the radio hunts the first {M.T3_CTRL_MAX} of {ctrls} control channels"
        self.status.set(msg + ". Not yet written to the radio.")
        if not cp.system_channels(n) and messagebox.askyesno(
                "LCN table", "This system has no channel yet. Add one so you can select it on the radio?", parent=self):
            self.sys_list.selection_clear(0, "end")
            self.sys_list.selection_set(self.sys_ids.index(n))
            self.new_channel()

    def edit_t3_table(self):
        n = self.cur_sys()
        if n is None or self.cp.systems[n].type != M.KIND_DMR_TRUNK:
            messagebox.showinfo("LCN table", "Select a DMR trunked system first.", parent=self)
            return
        import rr_client as R
        cur = "\n".join(f"{lcn or '?'} {M.mhz(rx)}{' c' if ctrl else ''}" for lcn, rx, tx, cc, ctrl
                        in self.cp.t3_table(n))
        r = Form(self, f"LCN table: {self.cp.systems[n].name}", [("t", "LCN and MHz, one channel a line", cur, "text")],
                 note=f"Capacity Max grants name a channel number (LCN) with no frequency rule. A line is an LCN and its "
                      f"frequency in MHz; '?' for the LCN (or a frequency alone) is one of the site's frequencies whose "
                      f"number isn't known: the radio tries those for a call it can't place and remembers where it "
                      f"heard it (Add found channels saves that). 'c' marks a control channel. Up to "
                      f"{M.T3_TABLE_MAX} lines; control channels go first. OK replaces the system's channels and turns "
                      f"its fixed plan off.").result
        if not r:
            return
        rows, bad = R.parse_lcn_table(r["t"])
        if bad:
            messagebox.showerror("LCN table", "Not understood (want an LCN and a frequency in MHz):\n" +
                                 "\n".join(bad[:10]), parent=self)
            return
        if rows:
            self.t3_table_into(rows, "Pasted", n)

    # The channels the radio's LCN probe found (the console keeps them in data/t3_probe_found.json)
    def add_found_t3(self):
        if not self.need():
            return
        cp = self.cp
        n = self.cur_sys()
        if n is None or cp.systems[n].type != M.KIND_DMR_TRUNK:
            dmr = [k for k, s in cp.systems.items() if s.type == M.KIND_DMR_TRUNK]
            if len(dmr) != 1:
                messagebox.showinfo("Found channels", "Select the DMR trunked system first.", parent=self)
                return
            n = dmr[0]
        import json
        path = os.path.join(work_dir("data"), "t3_probe_found.json")
        try:
            found = {int(k): int(v) for k, v in json.load(open(path, encoding="utf-8")).items()}
        except (OSError, ValueError):
            found = {}
        table = cp.t3_table(n)
        have = {lcn: rx for lcn, rx, *_ in table if lcn}
        new = {lcn: hz for lcn, hz in found.items() if have.get(lcn) != hz}
        if not new:
            messagebox.showinfo("Found channels", "Nothing new: the console saves what the radio finds (dev53 "
                                f"firmware, connected) and this system has all {len(found)} of them.", parent=self)
            return
        lines = "\n".join(f"LCN {lcn}: {M.mhz(hz)} MHz" for lcn, hz in sorted(new.items())[:20])
        if not messagebox.askyesno("Found channels", f"Add {len(new)} channel(s) the radio found to "
                                   f"'{cp.systems[n].name}'?\n\n{lines}", parent=self):
            return
        rows = [(lcn, hz, ctrl) for lcn, hz, tx, cc, ctrl in table if lcn not in new]
        self.t3_table_into([(lcn, hz, False) for lcn, hz in sorted(new.items())] + rows, "Found by the radio", n)
    # ── RX group lists ──
    def cur_list(self):
        s = self.rl_tree.selection()
        return int(s[0]) if s else None

    def show_list(self):
        self.rm_tree.delete(*self.rm_tree.get_children())
        n = self.cur_list()
        if self.cp is None or n is None:
            return
        contacts = self.cp.contacts()
        for k, m in enumerate(self.cp.rx_lists().get(n, ("", []))[1]):
            name, ident, _ = contacts.get(m, ("(missing contact)", "", 0))
            self.rm_tree.insert("", "end", iid=str(k), values=(m, name, ident))

    def new_list(self):
        if not self.need():
            return
        name = simpledialog.askstring("New RX group list", "List name (16 characters)", parent=self)
        if name and name.strip():
            try:
                n = self.cp.add_rx_list(name.strip()[:16], [])
            except M.CodeplugError as e:
                messagebox.showerror("RX group list", str(e), parent=self)
                return
            self.changed()
            self.rl_tree.selection_set(str(n))

    def rename_list(self):
        n = self.cur_list()
        if n is None:
            return
        name, members = self.cp.rx_lists()[n]
        v = simpledialog.askstring("Rename", "List name (16 characters)", initialvalue=name, parent=self)
        if v and v.strip():
            self.cp.set_rx_list(n, v.strip()[:16], members)
            self.changed()

    def delete_list(self):
        n = self.cur_list()
        if n is None:
            return
        name, _ = self.cp.rx_lists()[n]
        on = [c.n for c in self.cp.channels() if c.rx_list == n]
        if messagebox.askyesno("Delete", f"Delete the RX group list {name}?" + (
                f"\n\nChannels {', '.join(map(str, on))} use it and get no list." if on else ""), parent=self):
            self.cp.delete_rx_list(n)
            self.changed()

    def list_add(self):
        n = self.cur_list()
        if n is None:
            return
        members = self.cp.rx_lists()[n][1]
        rows = [(i, name, ident) for i, (name, ident, t) in sorted(self.cp.contacts().items())
                if t == 0 and i not in members]
        picked = Picker(self, "Add talk groups", ("#", "Name", "ID"), (50, 180, 120), rows).result
        if picked:
            try:
                out = self.add_to_list(n, picked)
            except M.CodeplugError as e:
                messagebox.showerror("RX group list", str(e), parent=self)
                return
            self.changed()
            if len(out) > 1:
                self.status.set(f"The list was full: the rest went into list(s) {', '.join(map(str, out[1:]))}.")

    def list_remove(self):
        n = self.cur_list()
        rm = {int(i) for i in self.rm_tree.selection()}
        if n is None or not rm:
            return
        name, members = self.cp.rx_lists()[n]
        self.cp.set_rx_list(n, name, [m for k, m in enumerate(members) if k not in rm])
        self.changed()

    def list_move(self, d):
        n = self.cur_list()
        sel = self.rm_tree.selection()
        if n is None or len(sel) != 1:
            return
        name, members = self.cp.rx_lists()[n]
        i, j = int(sel[0]), int(sel[0]) + d
        if 0 <= j < len(members):
            members[i], members[j] = members[j], members[i]
            self.cp.set_rx_list(n, name, members)
            self.changed()
            self.rm_tree.selection_set(str(j))

    def list_to_channels(self):
        n = self.cur_list()
        if n is None:
            return
        rows = [(c.n, c.name, M.KIND_NAMES.get(c.kind, c.mode_text())) for c in self.cp.channels()
                if c.kind == M.KIND_P25_TRUNK]
        picked = Picker(self, "Use the list on channels", ("#", "Name", "Mode"), (50, 180, 120), rows,
                        note="The picked trunked channels hear this list's talk groups (with Follow all off).").result
        for c in picked or []:
            self.cp.set_channel_rx_list(c, n)
        if picked:
            self.changed()

    def set_channel_list(self):
        sel = self.sel_channels()
        if not sel:
            return
        n = self.pick_list("RX group list", f"{len(sel)} channel(s) hear this list's talk groups (with Follow all "
                                            "off).")
        if n is None:
            return
        for c in sel:
            self.cp.set_channel_rx_list(c, n)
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
        if getattr(self, "vtree", None) is not None:
            self.voice_show()
        if self.on_open:
            self.on_open()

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
            if self._own_root is not None:
                self._own_root.destroy()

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

    def run_cps(self, label, cmd, path):
        """cps_client's read, write or verify of the codeplug regions, as its command line does them (this thread
        waits): (exit code, output)"""
        cc = self.cps
        self.events.put(("status", label))
        self.events.put(("prog", 0))

        def prog(done, total):
            self.events.put(("prog", done * 100 // max(total, 1)))
        regions = cc.REGIONS["codeplug"]
        import time
        for attempt in range(8):            # the console lets go of the port a moment after it is asked to
            try:
                cps = cc.open_cps(self.port_name(), None, offset=int(OFFSET, 0))
                break
            except Exception as e:          # noqa: BLE001 - the port: shown to the user
                low = str(e).lower()
                if attempt < 7 and ("access is denied" in low or "permission" in low or "in use" in low):
                    time.sleep(1)
                    continue
                return 2, f"error: {e}"
        try:
            if cmd == "read":
                img = cps.read_image(regions, progress=prog)
                with open(path, "wb") as f:
                    f.write(img)
                return 0, f"read {sum(e - s for s, e in regions)} bytes into {path}"
            if cmd == "write":
                img = cc.load_image(path)
                board = cc.rfoundryboards.from_debuglink_name(cps.info()["model"])
                cps.write_image(img, regions, reboot=True, progress=prog, protect=board)
                return 0, f"wrote {path}; the radio restarts"
            if cmd == "verify":
                img = cc.load_image(path)
                back = cps.read_image(regions, progress=prog)
                lo, hi = cc.SETTINGS_AREA
                d = cc.compare(img, back, regions,
                               skip=[cc.SETTINGS_AREA] if cc.area_kept(img[lo:hi], back[lo:hi]) else ())
                lines = [f"{addr:#08x}: file {x:#04x} radio {y:#04x}" for addr, x, y in d[:20]]
                return (0 if not d else 1), "\n".join(lines + ["match" if not d else f"{len(d)} bytes differ"])
            raise ValueError(cmd)
        except Exception as e:              # noqa: BLE001 - CpsError and the port's: shown to the user
            return 1, f"error: {e}"
        finally:
            cps.close()

    def explain(self, out):
        low = out.lower()
        if "access is denied" in low or "permissionerror" in low or "could not open port" in low:
            return ("The port is in use: close the radio console (or anything else using it) and try again.\n\n" + out)
        return out

    def in_thread(self, fn):
        if not self.cps:
            messagebox.showerror("Radio", "RadioFoundry's cps_client was not found: set RFOUNDRY_TOOLS to its tools "
                                 "folder.", parent=self)
            return
        if not self.port_name():
            messagebox.showerror("Radio", "Pick the programming cable's COM port.", parent=self)
            return
        if self.radio_hooks and not self.radio_hooks[0](self.port_name()):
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
                    if self.radio_hooks:
                        self.radio_hooks[1](self.port_name())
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
    ed = Editor(None, a.image, a.port)
    ed.master.mainloop()


if __name__ == "__main__":
    main()

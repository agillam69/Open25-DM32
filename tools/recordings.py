#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""The console's recordings: file names, the index (calls.csv), titles, export, and the Recordings window."""
from pathlib import Path
import csv
import io
import os
import shutil
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import wave
import zipfile

RATE = 8000
PATTERN = "{time}_TG{tg}_{name}"
TOKENS = ("date", "time", "tg", "name", "channel", "from", "who", "kind")
FIELDS = ["time", "tg", "name", "src", "who", "secs", "kind", "file", "channel", "enc", "title", "mhz", "rssi"]
LOCK = threading.RLock()        # calls.csv: the link thread adds rows, the window changes them


def safe(text, n=40):
    keep = "".join(c if c.isalnum() or c in " -_.+" else " " for c in str(text))
    return "_".join(keep.split())[:n].strip("_.")


def unique(path):
    """path, or path with _2, _3 ... when it is there already"""
    path, n = Path(path), 2
    p = path
    while p.exists():
        p = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return p


def file_stem(pattern, row):
    """A recording's file name (no .wav) from the pattern and its call"""
    t = str(row.get("time", ""))
    v = {"date": t[:10], "time": t[11:19].replace(":", ""), "tg": row.get("tg") or "0",
         "name": safe(str(row.get("name") or "").split(" [")[0], 24), "channel": safe(row.get("channel") or "", 16),
         "from": row.get("src") or "", "who": safe(row.get("who") or "", 24), "kind": row.get("kind") or ""}
    out = pattern or PATTERN
    for k in TOKENS:
        out = out.replace("{" + k + "}", str(v[k]))
    return safe(out, 120) or v["time"] or "call"


# ── the index ──
def read_index(rec_dir):
    """calls.csv's rows and its columns"""
    try:
        with open(Path(rec_dir) / "calls.csv", encoding="utf-8", newline="") as f:
            r = csv.DictReader(f)
            return list(r), list(r.fieldnames or [])
    except FileNotFoundError:
        return [], []


def write_index(rec_dir, rows, fields):
    path = Path(rec_dir) / "calls.csv"
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def add_row(rec_dir, row):
    """A finished call into calls.csv; an older index gets the columns it lacks"""
    with LOCK:
        path = Path(rec_dir) / "calls.csv"
        have = []
        if path.exists():
            with open(path, encoding="utf-8", newline="") as f:
                have = next(csv.reader(f), [])
        missing = [k for k in FIELDS if k not in have]
        if missing:
            rows, _ = read_index(rec_dir)
            have = have + missing
            write_index(rec_dir, rows, have)
        with open(path, "a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=have, extrasaction="ignore", restval="").writerow(row)


def same_file(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def locate(rec_dir, f):
    """An index row's file; when the recordings folder was moved, the same day and name under the new one"""
    p = Path(f)
    return p if p.is_file() else Path(rec_dir) / p.parent.name / p.name


def set_title(rec_dir, path, title):
    """Name a recording: the file becomes <time>_<title>.wav and calls.csv keeps the title. An empty title takes the
    title away and leaves the file's name. The new path. If the index can't be written (open in Excel), nothing
    changes"""
    with LOCK:
        path, title = Path(path), " ".join(str(title).split())
        rows, fields = read_index(rec_dir)
        row = next((r for r in rows if r.get("file") and same_file(locate(rec_dir, r["file"]), path)), None)
        new = path
        if title:
            clock = path.stem[:6] if path.stem[:6].isdigit() else ""
            stem = "_".join(x for x in (clock, safe(title, 80)) if x)
            if stem and stem != path.stem:
                new = unique(path.with_name(stem + path.suffix))
        if row is None:
            row = {"time": file_time(path), "secs": wav_secs(path)}
            rows.append(row)
        row["file"], row["title"] = str(new), title
        if new != path:
            os.rename(path, new)
        try:
            write_index(rec_dir, rows, fields + [k for k in FIELDS if k not in fields])
        except OSError:
            if new != path:
                os.rename(new, path)
            raise
        return new


def wav_secs(path):
    try:
        with wave.open(str(path), "rb") as w:
            return round(w.getnframes() / w.getframerate(), 1)
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0


def file_time(path):
    """When a recording without an index row was made: its date folder and HHMMSS name, else the file's own time"""
    path = Path(path)
    c, d = path.stem[:6], path.parent.name
    if c.isdigit() and len(c) == 6 and len(d) == 10 and d[4] == d[7] == "-":
        return f"{d} {c[:2]}:{c[2:4]}:{c[4:]}"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))


def listing(rec_dir):
    """Every recording there is, newest first: calls.csv's rows whose file exists, then files it doesn't name"""
    rec_dir = Path(rec_dir)
    with LOCK:
        rows, _ = read_index(rec_dir)
    out, seen = [], set()
    for r in rows:
        if not r.get("file"):
            continue
        p = locate(rec_dir, r["file"])
        key = os.path.normcase(os.path.abspath(str(p)))
        if key not in seen and p.is_file():
            seen.add(key)
            out.append({**r, "file": str(p)})
    for p in rec_dir.glob("????-??-??/*.wav"):
        if os.path.normcase(os.path.abspath(str(p))) not in seen:
            out.append({"time": file_time(p), "file": str(p), "secs": wav_secs(p)})
    return sorted(out, key=lambda r: str(r.get("time")), reverse=True)


# ── export ──
def label(row):
    """What an exported recording is called: date, time, and its title or its talk group and name"""
    t = str(row.get("time", ""))
    tg = f"TG{row['tg']} " if row.get("tg") not in (None, "", "0", 0) else ""
    name = row.get("title") or tg + str(row.get("name") or row.get("channel") or "").split(" [")[0]
    return safe(f"{t[:10]} {t[11:19].replace(':', '')} {name}", 120)


def named(rows):
    """[(row, file name)] oldest first, each name once"""
    out, taken = [], set()
    for r in sorted(rows, key=lambda r: str(r.get("time"))):
        n = base = label(r) or Path(r["file"]).stem
        k = 2
        while n.lower() in taken:
            n, k = f"{base}_{k}", k + 1
        taken.add(n.lower())
        out.append((r, n + ".wav"))
    return out


def list_text(pairs):
    f = io.StringIO(newline="")
    w = csv.writer(f)
    w.writerow(["file", "time", "title", "talk group", "name", "channel", "from", "from name", "seconds"])
    for r, n in pairs:
        w.writerow([n] + [r.get(k) or "" for k in ("time", "title", "tg", "name", "channel", "src", "who", "secs")])
    return "﻿" + f.getvalue()      # Excel reads it as UTF-8


def export_folder(rows, folder):
    """Copies into folder, with recordings.csv as the list. Nothing already there is replaced"""
    folder = Path(folder)
    done = []
    for r, n in named(rows):
        to = unique(folder / n)
        shutil.copy2(r["file"], to)
        done.append((r, to.name))
    unique(folder / "recordings.csv").write_bytes(list_text(done).encode("utf-8"))
    return len(done)


def export_zip(rows, path):
    pairs = named(rows)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for r, n in pairs:
            z.write(r["file"], n)
        z.writestr("recordings.csv", list_text(pairs))
    return len(pairs)


def export_joined(rows, path, load, gap_s=0.7):
    """One WAV, oldest call first, a short silence between calls. load(path) -> 16-bit samples at RATE"""
    pairs = named(rows)
    if any(same_file(r["file"], path) for r, _ in pairs):
        raise OSError("that file is one of the recordings being joined: pick another name")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        for i, (r, _) in enumerate(pairs):
            if i:
                w.writeframes(bytes(2 * int(RATE * gap_s)))
            w.writeframes(load(r["file"]).tobytes())
    return len(pairs)


class Window:
    """Record > Recordings: every recording, searched, played, named and exported"""

    def __init__(self, console, load):
        self.con, self.load = console, load
        self.win = w = tk.Toplevel(console.win)
        w.title("Recordings")
        w.geometry("980x560")
        w.minsize(760, 360)
        top = ttk.Frame(w, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Find").pack(side="left")
        self.find = tk.StringVar()
        ttk.Entry(top, textvariable=self.find, width=30).pack(side="left", padx=4)
        self.find.trace_add("write", lambda *_: self.fill())
        ttk.Label(top, text="Day").pack(side="left", padx=(10, 0))
        self.day = tk.StringVar(value="all")
        self.days = ttk.Combobox(top, textvariable=self.day, state="readonly", width=12)
        self.days.pack(side="left", padx=4)
        self.days.bind("<<ComboboxSelected>>", lambda e: self.fill())
        self.count = ttk.Label(top, text="")
        self.count.pack(side="right")

        btn = ttk.Frame(w, padding=8)
        btn.pack(side="bottom", fill="x")
        ttk.Button(btn, text="Play", command=self.play).pack(side="left", padx=2)
        ttk.Button(btn, text="Stop", command=console.stop_play).pack(side="left", padx=2)
        ttk.Button(btn, text="Name…", command=self.name).pack(side="left", padx=2)
        ex = ttk.Menubutton(btn, text="Export selected ▾")
        m = tk.Menu(ex, tearoff=False)
        m.add_command(label="Separate WAV files into a folder…", command=lambda: self.export("folder"))
        m.add_command(label="One joined WAV…", command=lambda: self.export("joined"))
        m.add_command(label="Zip file…", command=lambda: self.export("zip"))
        ex["menu"] = m
        ex.pack(side="left", padx=2)
        ttk.Button(btn, text="Select all", command=lambda: self.tree.selection_set(self.tree.get_children())).pack(
            side="left", padx=2)
        ttk.Button(btn, text="Refresh", command=self.reload).pack(side="left", padx=2)
        self.msg = ttk.Label(btn, text="", foreground="#666")
        self.msg.pack(side="left", padx=10)

        mid = ttk.Frame(w, padding=(8, 0))
        mid.pack(fill="both", expand=True)
        cols = (("Time", 130), ("Title", 190), ("TG", 60), ("Name", 180), ("Channel", 110), ("From", 150), ("Sec", 50))
        self.tree = ttk.Treeview(mid, columns=[c for c, _ in cols], show="headings", selectmode="extended")
        for c, width in cols:
            self.tree.heading(c, text=c)
            self.tree.column(c, width=width, anchor="w", stretch=c in ("Title", "Name"))
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.play() if self.tree.identify_row(e.y) else None)
        self.tree.bind("<F2>", lambda e: self.name())
        self.reload()

    def reload(self):
        self.rows = listing(self.con.settings.rec_dir())
        days = sorted({str(r.get("time"))[:10] for r in self.rows}, reverse=True)
        self.days["values"] = ["all"] + days
        if self.day.get() not in ["all"] + days:
            self.day.set("all")
        self.fill()

    def fill(self):
        words, day = self.find.get().lower().split(), self.day.get()
        self.tree.delete(*self.tree.get_children())
        n = 0
        for i, r in enumerate(self.rows):
            vals = (r.get("time") or "", r.get("title") or "", r.get("tg") or "",
                    str(r.get("name") or "").split(" [")[0], r.get("channel") or "",
                    f"{r.get('src') or ''} {r.get('who') or ''}".strip(), r.get("secs") or "")
            text = " ".join(map(str, vals)).lower()
            if (day == "all" or str(vals[0]).startswith(day)) and all(x in text for x in words):
                self.tree.insert("", "end", iid=str(i), values=vals)
                n += 1
        self.count.configure(text=f"{n} of {len(self.rows)} recordings")

    def picked(self):
        sel = [self.rows[int(i)] for i in self.tree.selection()]
        if not sel:
            self.msg.configure(text="select a recording first")
        return sel

    def play(self):
        sel = self.picked()
        if sel:
            self.con.play_file(sel[0]["file"])
            self.msg.configure(text=f"playing {Path(sel[0]['file']).name}")

    def name(self):
        sel = self.picked()
        if sel and self.con.name_recording(sel[0]["file"], sel[0].get("title") or "", self.win):
            self.reload()

    def export(self, how):
        sel = self.picked()
        if not sel:
            return
        stamp = time.strftime("recordings-%Y%m%d-%H%M")
        if how == "folder":
            to = filedialog.askdirectory(parent=self.win, title="Export into this folder")
        else:
            ext = ".wav" if how == "joined" else ".zip"
            to = filedialog.asksaveasfilename(parent=self.win, title="Export to", initialfile=stamp + ext,
                                              defaultextension=ext, filetypes=[(ext[1:].upper(), "*" + ext)])
        if not to:
            return
        try:
            n = (export_folder(sel, to) if how == "folder" else export_zip(sel, to) if how == "zip"
                 else export_joined(sel, to, self.load))
            self.msg.configure(text=f"{n} recording(s) exported to {to}")
        except Exception as e:          # noqa: BLE001
            messagebox.showerror("Export", f"The export stopped: {e}", parent=self.win)


def ask_title(parent, path, old=""):
    return simpledialog.askstring("Name this recording", f"Name for {Path(path).name}\n(empty: take the name away)",
                                  initialvalue=old, parent=parent)

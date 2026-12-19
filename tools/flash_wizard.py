# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Install or update the Open25 firmware on a Baofeng DM-32UV, step by step (the console's Setup menu).

Two routes:
  First install  the radio runs Baofeng's stock firmware. The AMBE+2 codec is never shipped: it is taken from
                 Baofeng's own firmware file (DM32.01.01.049.bin), which the user downloads, and merged into the image
                 on this PC (RadioFoundry's hrc7000_codec). The image goes in through the radio's bootloader (update
                 mode: PTT + SK1 at power on; serial_loader). The bootloader, the stock codeplug and the calibration
                 (data flash below 7 MB) are never written, so Baofeng's file flashed back restores stock. After the
                 first boot the settings area is given to the firmware (rfoundry_debug storage claim), saved first.
  Update         the radio already runs Open25 (or RadioFoundry): the codeplug is backed up (cps_client), then
                 rfoundry flash writes the firmware's own sectors and keeps the codec already in the radio.

Receive only: the firmware's trunked transmit side is compiled out. Nothing here transmits.
"""
import contextlib
import io
import os
import sys
import threading
import time
import queue
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

OFFSET = 0x700000
STOCK_NAME = "DM32.01.01.049.bin"
FROZEN = getattr(sys, "frozen", False)


def tool_dirs():
    here = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
    return [Path(d) for d in (os.environ.get("RFOUNDRY_TOOLS"), here / "upstream/tools", here.parent / "upstream/tools",
                              here.parent / "build/upstream/tools", "C:/o25/upstream/tools") if d]


def load_mod(name):
    """A RadioFoundry tools module: bundled in the exe, else from the usual places"""
    try:
        return __import__(name)
    except ImportError:
        pass
    for d in tool_dirs():
        if (d / f"{name}.py").is_file():
            sys.path.insert(0, str(d))
            return __import__(name)
    raise ImportError(f"{name}.py not found (set RFOUNDRY_TOOLS to RadioFoundry's tools folder)")


def rfoundry_cli():
    """RadioFoundry's flasher (the rfoundry package: bundled in the exe, else tools/rfoundry)"""
    try:
        from rfoundry import cli
        return cli
    except ImportError:
        pass
    for d in tool_dirs():
        if (d / "rfoundry/rfoundry/cli.py").is_file():
            sys.path.insert(0, str(d / "rfoundry"))
            from rfoundry import cli
            return cli
    raise ImportError("RadioFoundry's rfoundry package not found (set RFOUNDRY_TOOLS to its tools folder)")


def default_firmware(home):
    base = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent.parent
    for p in (base / "firmware/rfoundry_dm32.bin", Path(home) / "firmware/rfoundry_dm32.bin"):
        if p.is_file():
            return str(p)
    return ""


def serial_ports():
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except Exception:                       # noqa: BLE001
        return []


class _Out(io.TextIOBase):
    """print() of a tool run in this process, line by line into the wizard's log"""

    def __init__(self, put):
        self.put, self.buf = put, ""

    def write(self, s):
        self.buf += s.replace("\r", "\n")
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.put(line.rstrip())
        return len(s)


class Wizard(tk.Toplevel):
    """hooks (before(port) -> bool, after(port)): the console lets go of the port and takes it back"""

    def __init__(self, master, port="", home=".", hooks=None):
        super().__init__(master)
        self.title("Install or update the Open25 firmware")
        self.geometry("720x520")
        self.home = Path(home)
        self.hooks = hooks
        self.q = queue.Queue()
        self.busy = False
        self.route = tk.StringVar(value="update")
        self.port = tk.StringVar(value=port or "")
        self.fw = tk.StringVar(value=default_firmware(home))
        self.stock = tk.StringVar(value="")
        self.body = ttk.Frame(self, padding=12)
        self.body.pack(fill="both", expand=True)
        bar = ttk.Frame(self, padding=(12, 0, 12, 12))
        bar.pack(fill="x")
        self.back_b = ttk.Button(bar, text="< Back", command=self.back)
        self.back_b.pack(side="left")
        self.next_b = ttk.Button(bar, text="Next >", command=self.next)
        self.next_b.pack(side="right")
        self.pages = []
        self.show(self.page_start)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.pump)

    # ── frame ──
    def show(self, page, push=True):
        for w in self.body.winfo_children():
            w.destroy()
        if push:
            self.pages.append(page)
        self.next_b.configure(text="Next >", state="normal", command=self.next)
        self.back_b.configure(state="normal" if len(self.pages) > 1 else "disabled")
        page()

    def back(self):
        if self.busy or len(self.pages) < 2:
            return
        self.pages.pop()
        self.show(self.pages[-1], push=False)

    def next(self):
        nxt = getattr(self, "_next", None)
        if nxt:
            nxt()

    def text(self, s, **kw):
        ttk.Label(self.body, text=s, wraplength=680, justify="left", **kw).pack(anchor="w", pady=(0, 8))

    def log_box(self):
        self.log = tk.Text(self.body, height=12, width=90, state="disabled")
        self.log.pack(fill="both", expand=True, pady=(6, 0))
        self.prog = ttk.Progressbar(self.body, maximum=100)
        self.prog.pack(fill="x", pady=4)

    def say(self, line):
        self.q.put(("log", line))

    def pump(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log" and getattr(self, "log", None) and self.log.winfo_exists():
                    self.log.configure(state="normal")
                    self.log.insert("end", val + "\n")
                    self.log.see("end")
                    self.log.configure(state="disabled")
                elif kind == "prog" and getattr(self, "prog", None) and self.prog.winfo_exists():
                    self.prog["value"] = val
                elif kind == "hook_after":
                    self.hooks[1](val)
                elif kind == "done":
                    self.busy = False
                    ok, then = val
                    self.next_b.configure(state="normal")
                    self.back_b.configure(state="normal")
                    if then:
                        then(ok)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self.pump)

    def run(self, fn, then=None, release=True):
        """fn() in a thread (the console has let go of the port); then(ok) back on the window's thread"""
        port = self.port.get().strip()
        if release and self.hooks and not self.hooks[0](port):
            return
        self.busy = True
        self.next_b.configure(state="disabled")
        self.back_b.configure(state="disabled")

        def go():
            ok = False
            try:
                fn()
                ok = True
            except Exception as e:          # noqa: BLE001 - shown to the user
                self.say(f"error: {e}")
            finally:
                if release and self.hooks:
                    self.q.put(("hook_after", port))
                self.q.put(("done", (ok, then)))
        threading.Thread(target=go, daemon=True).start()

    def close(self):
        if self.busy and not messagebox.askyesno("Firmware", "Writing is in progress. Closing the window doesn't stop "
                                                 "it. Close anyway?", parent=self):
            return
        self.destroy()

    # ── pages ──
    def page_start(self):
        self.text("This installs the Open25 P25 firmware on a Baofeng DM-32UV, or updates it. It is receive only: the "
                  "trunked transmit side is not in it. Flashing can leave a radio unusable until it is flashed again; "
                  "follow each step. Use the DM-32 programming cable.", font=("", 10))
        f = ttk.LabelFrame(self.body, text="The radio runs", padding=8)
        f.pack(fill="x", pady=4)
        ttk.Radiobutton(f, text="Open25 (or RadioFoundry) already: update it", value="update",
                        variable=self.route).pack(anchor="w")
        ttk.Radiobutton(f, text="Baofeng's stock firmware: first install (needs Baofeng's firmware file for the codec)",
                        value="stock", variable=self.route).pack(anchor="w")
        g = ttk.Frame(self.body)
        g.pack(fill="x", pady=8)
        ttk.Label(g, text="Cable port").grid(row=0, column=0, sticky="w")
        ttk.Combobox(g, textvariable=self.port, values=serial_ports(), width=12).grid(row=0, column=1, sticky="w",
                                                                                     padx=6)
        ttk.Label(g, text="Firmware").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(g, textvariable=self.fw, width=64).grid(row=1, column=1, sticky="we", padx=6)
        ttk.Button(g, text="Browse...", command=lambda: self.pick(self.fw, "rfoundry_dm32.bin")).grid(row=1, column=2)
        self.text("The firmware is firmware/rfoundry_dm32.bin in this download.")
        self._next = self.start_next

    def pick(self, var, what):
        p = filedialog.askopenfilename(parent=self, title=f"Choose {what}", filetypes=[("Firmware", "*.bin"),
                                                                                       ("All files", "*.*")])
        if p:
            var.set(p)

    def start_next(self):
        if not self.port.get().strip():
            messagebox.showerror("Firmware", "Choose the cable's COM port.", parent=self)
            return
        if not Path(self.fw.get()).is_file():
            messagebox.showerror("Firmware", "Choose the firmware file (rfoundry_dm32.bin).", parent=self)
            return
        self.show(self.page_update if self.route.get() == "update" else self.page_stock)

    # update route
    def page_update(self):
        self.text("Update. The radio stays switched on, running Open25, cable in. The wizard:")
        self.text("1. backs the codeplug up (backup/radio-before-update-<date>.bin);\n"
                  "2. writes the firmware's own sectors (the codec already in the radio is kept);\n"
                  "3. the radio restarts with its codeplug as it was.\n"
                  "The console lets go of the cable meanwhile and connects again after.")
        self.log_box()
        self.next_b.configure(text="Back up and update")
        self._next = lambda: self.confirm("Back up the codeplug and update the firmware now?", self.do_update)

    def confirm(self, q, fn):
        if messagebox.askyesno("Firmware", q, parent=self):
            fn()

    def backup(self, name, port):
        """Worker thread: no Tk here (values come in as arguments, results go out through the queue)"""
        cc = load_mod("cps_client")
        out = self.home / "backup" / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.bin"
        out.parent.mkdir(parents=True, exist_ok=True)
        self.say(f"reading the codeplug into {out} ...")
        cps = cc.open_cps(port, None, offset=OFFSET)
        try:
            img = cps.read_image(cc.REGIONS["codeplug"],
                                 progress=lambda d, t: self.q.put(("prog", d * 100 // max(t, 1))))
        finally:
            with contextlib.suppress(Exception):
                cps.close()
        out.write_bytes(img)
        self.say(f"backed up ({len(img)} bytes)")
        return out

    def do_update(self):
        fw, port = self.fw.get(), self.port.get().strip()

        def go():
            self.backup("radio-before-update", port)
            cli = rfoundry_cli()
            self.say("writing the firmware (rfoundry flash) ...")
            out = _Out(self.say)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = cli.main(["flash", fw, "--board", "dm32", "--port", port, "--no-reporting", "--yes"])
            if rc:
                raise RuntimeError(f"rfoundry flash stopped (exit {rc}); the codeplug backup is in backup/")
            self.say("done: the radio restarts.")
        self.run(go, then=lambda ok: ok and self.show(self.page_done))

    # first install route
    def page_stock(self):
        self.text(f"First install. The radio's DMR/P25 voice codec belongs to its maker and is never in this download. "
                  f"The wizard takes it from Baofeng's own firmware file, {STOCK_NAME}, on this PC (checked by its "
                  f"SHA-256). Download it from Baofeng's website (DM-32UV firmware) and choose it here. Keep it: flashing it back "
                  f"returns the radio to stock.")
        g = ttk.Frame(self.body)
        g.pack(fill="x")
        ttk.Entry(g, textvariable=self.stock, width=70).pack(side="left", padx=(0, 6))
        ttk.Button(g, text="Browse...", command=lambda: self.pick(self.stock, STOCK_NAME)).pack(side="left")
        self.stock_ok = ttk.Label(self.body, text="")
        self.stock_ok.pack(anchor="w", pady=6)
        self.text("Nothing on the radio changes yet. The stock codeplug and the factory calibration (data flash below "
                  "7 MB) and the bootloader are never written.")
        self._next = self.stock_next

    def merged_image(self):
        fl, cd = load_mod("serial_loader"), load_mod("hrc7000_codec")
        model = fl.MODELS["dm32"]
        raw, _ = fl.load(self.fw.get(), model)
        for n in fl.check_image(raw, model):
            self.say(n)
        if not fl.has_codec_slot(raw, model):
            prof, code, tables = cd.extract(Path(self.stock.get()).read_bytes())
            raw = cd.merge(raw, prof, code, tables)
            self.say(f"codec merged from {Path(self.stock.get()).name}: image {len(raw)} bytes")
        return raw

    def stock_next(self):
        try:
            self.image = self.merged_image()
        except Exception as e:              # noqa: BLE001
            self.stock_ok.configure(text=f"not usable: {e}")
            return
        self.stock_ok.configure(text="checked: the codec is merged")
        self.show(self.page_bootloader)

    def page_bootloader(self):
        self.text("Put the radio in update mode:", font=("", 10, "bold"))
        self.text("1. Switch the radio OFF.\n"
                  "2. Hold PTT and SK1 (the side key just below PTT) and switch it on while holding both.\n"
                  "3. The green LED lights and the screen stays dark: that is update mode. Release the keys.\n"
                  "4. Leave the cable connected, then press Write the firmware.\n"
                  "The radio erases its old firmware first (up to 15 s), then the blocks are written.")
        self.log_box()
        self.next_b.configure(text="Write the firmware")
        self._next = lambda: self.confirm("Is the green LED on (update mode)? Write the Open25 firmware now?",
                                          self.do_stock)

    def do_stock(self):
        raw, port, name = self.image, self.port.get().strip(), Path(self.fw.get()).name

        def go():
            fl = load_mod("serial_loader")
            sp = fl.SerialPort(port)
            try:
                fl.Flasher(sp, log=self.say, progress=lambda d, t: self.q.put(("prog", d * 100 // max(t, 1))),
                           model=fl.MODELS["dm32"]).flash(raw, name)
            finally:
                sp.close()
            self.say("written: the radio restarts. If it stays dark, remove and refit the battery and switch it on.")
        self.run(go, then=lambda ok: ok and self.show(self.page_first_boot), release=True)

    def page_first_boot(self):
        self.text("Wait for the Open25 home screen (if the screen is dark: battery out and in, switch on). Then the "
                  "wizard checks the radio and, the first time, gives the firmware its settings area (the stock "
                  "firmware's data there is saved to backup/ first; the stock codeplug below 7 MB isn't touched).")
        self.log_box()
        self.next_b.configure(text="Check the radio")
        self._next = self.do_first_boot

    def do_first_boot(self):
        port = self.port.get().strip()

        def go():
            rd = load_mod("rfoundry_debug")
            end = time.monotonic() + 120
            link = None
            while link is None:
                try:
                    link = rd.DebugLink(port, 1.5)
                    link.ping()
                except Exception:           # noqa: BLE001 - not up yet
                    link = None
                    if time.monotonic() > end:
                        raise RuntimeError("no answer from the radio after 2 minutes (is it on, with the cable in?)")
                    time.sleep(2)
            with link:
                info = link.storage_info()
                self.say(f"settings area: {info['region']}")
                if info["region"] == "foreign":
                    out = self.home / "backup" / "storage-before-claim"
                    rd.storage_dump(link, str(out), info)
                    self.say(f"stock data in the settings area saved to {out}")
                    link.storage_claim(link.chip()["token"])
                    for _ in range(40):
                        time.sleep(0.5)
                        if link.storage_info()["region"] == "ours":
                            break
                    self.say("settings area: " + link.storage_info()["region"])
                elif info["region"] == "none":
                    raise RuntimeError("the firmware found no usable data flash: it can't keep a codeplug")
            self.say("the radio runs Open25.")
        self.run(go, then=lambda ok: ok and self.show(self.page_done))

    def page_done(self):
        self.text("Done.", font=("", 11, "bold"))
        if self.route.get() == "stock":
            self.text("The radio has no channels yet. Next: Codeplug > Codeplug editor... (or Read from radio), add a "
                      "trunked system and its control channels, talk groups (type them, import a RadioReference CSV "
                      "export, or download them with Codeplug > RadioReference), channels and zones, then Write to "
                      "radio. See SETUP.md in this download.")
        else:
            self.text("The radio restarts with its codeplug. The backup is in the backup folder.")
        self.next_b.configure(text="Close", command=self.destroy)
        self.back_b.configure(state="disabled")

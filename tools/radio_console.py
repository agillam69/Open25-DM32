#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
"""Radio console: the DM-32's screen, keys and speaker on a PC over the K1 programming cable's debug link.

    python tools/radio_console.py --port COM17

The screen is read a few times a second and drawn twice its size (--scale). The keypad and the keyboard press the radio's
keys (arrows, Enter = OK/green, Esc/Backspace = back/red, 0-9, * and #, M = monitor). The speaker comes from firmware
with the speaker tap (CONFIG_SPK_TAP, r15-trunk-dev4 and later): P25 and DMR voice and beeps, not FM, whose audio the
RF chip routes itself. Receive only: the console has no PTT.

Needs pyserial, numpy and sounddevice, and RadioFoundry's tools/rfoundry_debug.py (found in build/upstream/tools,
C:/o25/upstream/tools, or --rfoundry-tools).
"""
from pathlib import Path
import argparse
import collections
import queue
import struct
import sys
import threading
import time
import tkinter as tk

ROOT = Path(__file__).resolve().parents[1]

CMD_SPK_TAP = 0x25
TAP_START, TAP_READ, TAP_STOP = 1, 2, 3
TAP_REC = 4 + 2 + 1 + 80
RATE = 8000

STEP = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
        107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
        876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
        5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
        27086, 29794, 32767]
INDEX = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]


def ima_decode(pred, idx, data):
    """160 samples from one block: its starting predictor and step index, then low nibble first"""
    out = []
    for byte in data:
        for code in (byte & 0x0F, byte >> 4):
            step = STEP[idx]
            vp = step >> 3
            if code & 4:
                vp += step
            if code & 2:
                vp += step >> 1
            if code & 1:
                vp += step >> 2
            pred = max(-32768, min(32767, pred - vp if code & 8 else pred + vp))
            idx = max(0, min(88, idx + INDEX[code]))
            out.append(pred)
    return out


def find_debuglink(extra):
    for d in ([Path(extra)] if extra else []) + [ROOT / "build/upstream/tools", Path("C:/o25/upstream/tools")]:
        if (d / "rfoundry_debug.py").is_file():
            sys.path.insert(0, str(d))
            import rfoundry_debug
            return rfoundry_debug
    raise SystemExit("rfoundry_debug.py not found: prepare the source (tools/prepare_upstream.py) or pass --rfoundry-tools")


class Player:
    """8 kHz mono out of a jitter buffer: starts after a short fill, plays silence when it runs dry"""

    def __init__(self, sd, np, prefill_ms=240):
        self.np = np
        self.buf = collections.deque()
        self.lock = threading.Lock()
        self.prefill = RATE * prefill_ms // 1000
        self.queued = 0
        self.playing = False
        self.gain = 1.0
        self.muted = False
        self.level = 0.0
        self.stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=160, callback=self._cb)
        self.stream.start()

    def push(self, samples):
        with self.lock:
            self.buf.append(samples)
            self.queued += len(samples)
            if self.queued > RATE:             # more than a second behind: drop the oldest
                while self.queued > self.prefill and self.buf:
                    self.queued -= len(self.buf.popleft())

    def _cb(self, out, frames, t, status):
        np = self.np
        need = frames
        parts = []
        with self.lock:
            if not self.playing and self.queued >= self.prefill:
                self.playing = True
            while self.playing and need and self.buf:
                head = self.buf[0]
                take = head[:need]
                parts.append(take)
                need -= len(take)
                self.queued -= len(take)
                if len(take) == len(head):
                    self.buf.popleft()
                else:
                    self.buf[0] = head[len(take):]
            if need and self.playing and not self.buf:
                self.playing = False             # ran dry: fill again before playing on
        pcm = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
        if len(pcm) < frames:
            pcm = np.concatenate([pcm, np.zeros(frames - len(pcm), dtype=np.int16)])
        if len(pcm):
            self.level = float(np.abs(pcm).max()) / 32768.0
        g = 0.0 if self.muted else self.gain
        out[:, 0] = np.clip(pcm.astype(np.float32) * g, -32768, 32767).astype(np.int16)

    def close(self):
        self.stream.stop()
        self.stream.close()


class Link(threading.Thread):
    """The only user of the serial port: keys first, then the speaker, the screen and the status in turn"""

    def __init__(self, rd, port, player, frames, status):
        super().__init__(daemon=True)
        self.rd = rd
        self.port = port
        self.player = player
        self.frames = frames
        self.status = status
        self.keys = queue.Queue()
        self.stop = threading.Event()
        self.tap = player is not None
        self.np = player.np if player else None

    def say(self, **kv):
        self.status.put(kv)

    def run(self):
        while not self.stop.is_set():
            try:
                self.dl = self.rd.DebugLink(self.port, timeout=1.5)
                self.say(link=f"connected on {self.port}")
                self.loop()
            except Exception as e:            # the radio restarted, the cable came out: try again
                self.say(link=f"no link: {e}")
                time.sleep(2)
            finally:
                try:
                    self.dl.s.close()
                except Exception:
                    pass

    def loop(self):
        rd = self.rd
        next_shot = next_view = 0.0
        if self.tap:
            try:
                self.dl.request(CMD_SPK_TAP, bytes([TAP_START]))
                self.say(audio="speaker tap on")
            except rd.DebugLinkError:
                self.tap = False
                self.say(audio="no audio: this firmware has no speaker tap (needs r15-trunk-dev4)")
        expect = None
        while not self.stop.is_set():
            while not self.keys.empty():
                name, gesture = self.keys.get_nowait()
                self.dl.key(name, gesture)
                next_shot = 0.0
            if self.tap:
                expect = self.read_audio(expect)
            now = time.monotonic()
            if now >= next_shot:
                info, data, _ = self.dl.screenshot(tries=2)
                w, h, rows = rd.to_rgb(info, data, crop=True)
                self.frames.put((w, h, b"".join(rows)))
                next_shot = time.monotonic() + 0.25     # from the end of the read: the link gets time for the rest
            elif now >= next_view:
                v = self.dl.view(["core", "channel", "p25_trunk"])
                self.say(view=v)
                next_view = now + 2.0
            else:
                time.sleep(0.03)
        if self.tap:
            try:
                self.dl.request(CMD_SPK_TAP, bytes([TAP_STOP]))
            except Exception:
                pass

    def read_audio(self, expect):
        _, r = self.dl.request(CMD_SPK_TAP, bytes([TAP_READ]))
        written, dropped, n = struct.unpack_from("<IIB", r)
        o = 9
        for _ in range(n):
            seq, pred, idx = struct.unpack_from("<IhB", r, o)
            if expect is not None and seq != expect:
                lost = (seq - expect) & 0xFFFFFFFF
                if lost < 50:               # a short gap: keep the timing with silence
                    self.player.push(self.np.zeros(160 * lost, dtype=self.np.int16))
            self.player.push(self.np.array(ima_decode(pred, idx, r[o + 7:o + 87]), dtype=self.np.int16))
            expect = (seq + 1) & 0xFFFFFFFF
            o += TAP_REC
        return expect


KEYPAD = [
    [("Menu/OK", "ok"), ("Up", "up"), ("Back", "back")],
    [("Left", "left"), ("Down", "down"), ("Right", "right")],
    [("1", "1"), ("2", "2"), ("3", "3")],
    [("4", "4"), ("5", "5"), ("6", "6")],
    [("7", "7"), ("8", "8"), ("9", "9")],
    [("*", "star"), ("0", "0"), ("#", "hash")],
]
KEYBOARD = {"Up": "up", "Down": "down", "Left": "left", "Right": "right", "Return": "ok", "KP_Enter": "ok",
            "Escape": "back", "BackSpace": "back", "asterisk": "star", "numbersign": "hash", "m": "monitor",
            "M": "monitor"}
KEYBOARD.update({str(d): str(d) for d in range(10)})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="COM17")
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--rfoundry-tools")
    a = ap.parse_args()
    rd = find_debuglink(a.rfoundry_tools)

    player = None
    audio_note = "audio off"
    if not a.no_audio:
        try:
            import numpy as np
            import sounddevice as sd
            player = Player(sd, np)
            audio_note = "waiting for the radio"
        except Exception as e:
            audio_note = f"no audio on this PC: {e}"

    frames, status = queue.Queue(), queue.Queue()
    link = Link(rd, a.port, player, frames, status)

    root = tk.Tk()
    root.title("DM-32 console")
    root.configure(bg="#1d1f21")
    fg, dim = "#e6e6e6", "#9a9a9a"

    screen = tk.Label(root, bg="black", bd=0)
    screen.grid(row=0, column=0, rowspan=3, padx=12, pady=12)
    info = tk.Label(root, text="", fg=fg, bg="#1d1f21", justify="left", anchor="w", font=("Consolas", 10))
    info.grid(row=3, column=0, sticky="we", padx=12)
    linkl = tk.Label(root, text="connecting...", fg=dim, bg="#1d1f21", anchor="w", font=("Segoe UI", 9))
    linkl.grid(row=4, column=0, columnspan=2, sticky="we", padx=12, pady=(0, 8))

    pad = tk.Frame(root, bg="#1d1f21")
    pad.grid(row=0, column=1, padx=(0, 12), pady=12, sticky="n")

    def send(name, gesture=None):
        link.keys.put((name, rd.PRESS if gesture is None else gesture))

    for r, row in enumerate(KEYPAD):
        for c, (label, name) in enumerate(row):
            b = tk.Button(pad, text=label, width=7, command=lambda n=name: send(n))
            b.grid(row=r, column=c, padx=2, pady=2)
            b.bind("<Button-3>", lambda e, n=name: send(n, rd.LONG))    # right click: a long press
    tk.Button(pad, text="Monitor", width=24, command=lambda: send("monitor")).grid(row=6, column=0, columnspan=3,
                                                                                 pady=(6, 2))
    tk.Label(pad, text="right click: long press", fg=dim, bg="#1d1f21", font=("Segoe UI", 8)).grid(
        row=7, column=0, columnspan=3)

    audio = tk.Frame(root, bg="#1d1f21")
    audio.grid(row=1, column=1, padx=(0, 12), sticky="n")
    tk.Label(audio, text="PC volume", fg=fg, bg="#1d1f21").grid(row=0, column=0, sticky="w")
    vol = tk.Scale(audio, from_=0, to=400, orient="horizontal", length=200, showvalue=False, bg="#1d1f21",
                   fg=fg, highlightthickness=0)
    vol.set(100)
    vol.grid(row=1, column=0, columnspan=2)
    muted = tk.BooleanVar(value=False)
    tk.Checkbutton(audio, text="Mute", variable=muted, fg=fg, bg="#1d1f21", selectcolor="#333",
                   activebackground="#1d1f21").grid(row=2, column=0, sticky="w")
    meter = tk.Canvas(audio, width=200, height=8, bg="#333", highlightthickness=0)
    meter.grid(row=3, column=0, columnspan=2, pady=4)
    bar = meter.create_rectangle(0, 0, 0, 8, fill="#4caf50", width=0)
    audiol = tk.Label(audio, text=audio_note, fg=dim, bg="#1d1f21", wraplength=200, justify="left",
                      font=("Segoe UI", 8))
    audiol.grid(row=4, column=0, columnspan=2, sticky="w")

    def on_key(e):
        name = KEYBOARD.get(e.keysym) or KEYBOARD.get(e.char)
        if name:
            send(name)
    root.bind("<Key>", on_key)

    img = {"photo": None}

    def poll():
        try:
            while True:
                w, h, rgb = frames.get_nowait()
                photo = tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + rgb, format="PPM")
                if a.scale > 1:
                    photo = photo.zoom(a.scale)
                img["photo"] = photo
                screen.configure(image=photo)
        except queue.Empty:
            pass
        try:
            while True:
                kv = status.get_nowait()
                if "link" in kv:
                    linkl.configure(text=kv["link"])
                if "audio" in kv:
                    audiol.configure(text=kv["audio"])
                if "view" in kv:
                    v = kv["view"]
                    state = {"0": "off", "1": "finding system", "2": "control channel", "3": "voice"}.get(
                        str(v.get("p25t.state")), str(v.get("p25t.state", "-")))
                    lines = [f"{v.get('ch.name') or v.get('channel_name', '')}   RSSI {v.get('rssi_dbm', '?')} dBm"]
                    if str(v.get("p25t.on")) == "1":
                        cc = int(v.get("p25t.cc_hz") or 0) / 1e6
                        lines.append(f"trunk: {state}   CC {cc:.4f} MHz")
                        tg = v.get("p25t.tg", "0")
                        if str(tg) != "0":
                            lines.append(f"TG {tg}  from {v.get('p25t.src', '?')}")
                        lines.append(f"blocks {v.get('p25t.blocks')}  CRC failed {v.get('p25t.crc_fail')}  "
                                      f"follows {v.get('p25t.follows')}")
                    info.configure(text="\n".join(lines))
        except queue.Empty:
            pass
        if player:
            player.gain = vol.get() / 100.0
            player.muted = muted.get()
            meter.coords(bar, 0, 0, int(200 * min(1.0, player.level)), 8)
        root.after(50, poll)

    def close():
        link.stop.set()
        link.join(timeout=3)
        if player:
            player.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    link.start()
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()

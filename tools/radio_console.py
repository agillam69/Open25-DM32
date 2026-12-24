#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Radio console: the DM-32's screen, keys and speaker on a PC over the K1 programming cable's debug link.

    python tools/radio_console.py --port COM17

The screen is read a few times a second and drawn twice its size (--scale). The keypad and the keyboard press the radio's
keys (arrows, Enter = OK/green, Esc/Backspace = back/red, 0-9, * and #, M = monitor). The speaker comes from firmware
with the speaker tap (CONFIG_SPK_TAP, r15-trunk-dev4 and later): P25 and DMR voice and beeps, not FM, whose audio the
RF chip routes itself. Receive only: the console has no PTT.

Needs pyserial, numpy and sounddevice, and RadioFoundry's tools/rfoundry_debug.py (found in build/upstream/tools,
C:/o25/upstream-rw/tools, or --rfoundry-tools).

Console features (none of them change the radio or its codeplug):
  * Calls: a history of the calls heard (talk group, name, talker, length); each can be recorded to its own WAV
    (recordings/<date>/, with calls.csv as the index): all calls, or only / all but listed talk groups.
  * Phase 2 (TDMA): with firmware that has the Phase 2 slot tap (the Phase 2 build), the PC decodes the radio's
    two-slot voice channels (tools/p25p2, mbelib as p2mbe.dll) and plays and records them like the rest.
  * Settings (Console > Settings): recording, audio output and buffer, screen zoom and refresh, panels, Phase 2.
    Kept in console_settings.json beside the logs.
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
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recordings                                       # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FROZEN = getattr(sys, "frozen", False)
BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def home():
    """Where data/, logs/, recordings/ and the settings live: OPEN25_HOME, else beside this script (for the exe:
    C:/o25 when that folder exists, else beside the exe)"""
    import os
    if os.environ.get("OPEN25_HOME"):
        return Path(os.environ["OPEN25_HOME"])
    if FROZEN:
        return Path("C:/o25") if Path("C:/o25").is_dir() else Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent

CMD_SPK_TAP = 0x60    # 0x25 (before dev53) is RadioWorks' SUPPORT
CMD_P25_MOT = 0x62     # Motorola grants switch (r15-trunk-dev13+): op 0 status, 1 on, 2 off
CMD_TG = 0x63          # talk group lockout and hold (r15-trunk-dev25+, tg_ctl.h): op, tg u16 ->
                       # status, held u16, last u16, n u8, n x tg u16
TG_LIST, TG_LOCK, TG_UNLOCK, TG_CLEAR, TG_HOLD, TG_RELEASE = range(6)
TAP_START, TAP_READ, TAP_STOP = 1, 2, 3
TAP_REC = 4 + 2 + 1 + 80
RATE = 8000
QUIET = 300            # a speaker block whose peak stays under this is silence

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
    if FROZEN and not extra:
        try:
            import rfoundry_debug       # bundled into the exe
            return rfoundry_debug
        except ImportError:
            pass
    for d in ([Path(extra)] if extra else []) + [ROOT / "build/upstream/tools", Path("C:/o25/upstream-rw/tools"),
                                                 home() / "upstream/tools"]:
        if (d / "rfoundry_debug.py").is_file():
            sys.path.insert(0, str(d))
            import rfoundry_debug
            return rfoundry_debug
    raise SystemExit("rfoundry_debug.py not found: prepare the source (tools/prepare_upstream.py) or pass --rfoundry-tools")


SET_APX_PERMIT = 38         # the radio's SETTING id (debuglink_view_radio.c, dev70)


class Player:
    """8 kHz mono out of a jitter buffer: starts after a short fill, plays silence when it runs dry"""

    def __init__(self, sd, np, prefill_ms=160, device=None):
        self.np = np
        self.buf = collections.deque()
        self.lock = threading.Lock()
        self.prefill = RATE * prefill_ms // 1000
        self.queued = 0
        self.playing = False
        self.gain = 1.0
        self.muted = False
        self.level = 0.0
        self.clip = None                     # a recording played back (int16 at RATE), over the live audio
        self.clip_pos = 0
        self.stream = None
        self.move(sd, device)

    def move(self, sd, device):
        """Play on this device from now on; on an error it stays on the one before"""
        s = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=160, callback=self._cb, device=device)
        self.close()
        self.stream, self.device = s, device
        s.start()

    def push(self, samples):
        with self.lock:
            self.buf.append(samples)
            self.queued += len(samples)
            if self.queued > RATE:             # more than a second behind: drop the oldest
                while self.queued > self.prefill and self.buf:
                    self.queued -= len(self.buf.popleft())

    def play_clip(self, pcm):
        with self.lock:
            self.clip, self.clip_pos = pcm, 0

    def stop_clip(self):
        with self.lock:
            self.clip = None

    def clip_state(self):
        """(seconds played, seconds long) of the recording playing, else None"""
        c = self.clip
        return None if c is None else (self.clip_pos / RATE, len(c) / RATE)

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
        mix = pcm.astype(np.float32) * g
        with self.lock:
            c = self.clip
            if c is not None:
                part = c[self.clip_pos:self.clip_pos + frames]
                self.clip_pos += len(part)
                if self.clip_pos >= len(c):
                    self.clip = None
        if c is not None and len(part):
            # the recording over live audio turned down, at the volume slider's level even when live is muted
            mix *= 0.25
            mix[:len(part)] += part.astype(np.float32) * max(self.gain, 0.05)
            self.level = max(self.level, float(np.abs(part).max()) / 32768.0)
        out[:, 0] = np.clip(mix, -32768, 32767).astype(np.int16)

    def close(self):
        s, self.stream = self.stream, None
        if s:
            try:
                s.close()
            except Exception:               # noqa: BLE001  the device was unplugged
                pass


REFUSE = {"1": "encrypted", "2": "TDMA (Phase 2)", "3": "no channel plan yet", "4": "voice channel dead here (skipped 15 s)"}
TRUNK_EVENTS = ("p25t.state", "p25t.cc_hz", "p25t.site", "p25t.hunts", "p25t.cc_lost", "p25t.grants",
                "p25t.follows", "p25t.tg", "p25t.voice_hz", "p25t.refused_tg", "p25t.no_iden", "p25t.voice_lost",
                "p25t.wrong_sys", "p25.voice", "p25v.frames", "p25t.scans", "p25t.heard")


class TgNames:
    """Talk group names from RadioReference exports (trs_tg_<sid>.csv and trs_sites_<sid>.csv in data/ beside this
    script, or OPEN25_HOME/data): the radio has no room for them. The system is the one whose sites list the control
    channel the radio holds"""

    def __init__(self):
        import csv
        import os
        base = home() / "data"
        self.tgs, self.ccs = {}, {}
        for f in sorted(base.glob("trs_tg_*.csv")) if base.is_dir() else []:
            sid = f.stem.split("_")[-1]
            try:
                self.tgs[sid] = {int(r["Decimal"]): (r["Alpha Tag"], r["Mode"], r["Category"], r["Description"])
                                 for r in csv.DictReader(open(f, encoding="utf-8-sig"))}
                sf = base / f"trs_sites_{sid}.csv"
                if sf.exists():
                    for r in csv.DictReader(open(sf, encoding="utf-8-sig")):
                        for x in r["Frequencies"].split(","):
                            x = x.strip().rstrip("c")
                            if x:
                                self.ccs[int(round(float(x) * 1e6))] = sid
            except (OSError, KeyError, ValueError):
                continue

    def name(self, tg, cc_hz=0):
        try:
            tg = int(tg)
        except (TypeError, ValueError):
            return ""
        sid = self.ccs.get(int(cc_hz or 0))
        order = ([sid] if sid in self.tgs else []) + [k for k in self.tgs if k != sid]
        for k in order:
            t = self.tgs[k].get(tg)
            if t:
                return f"{t[0]} [{t[2]}, {t[1]}]"
        return ""


TG_NAMES = None
UNIT_NAMES = None


def unit_name(uid):
    """A radio's name from data/radio_ids.csv ("Radio Name,Radio ID", e.g. the Victorian Emergency Services Radio
    IDs list), "" when unknown"""
    global UNIT_NAMES
    if UNIT_NAMES is None:
        import csv
        import os
        UNIT_NAMES = {}
        f = home() / "data" / "radio_ids.csv"
        try:
            for r in csv.DictReader(open(f, encoding="utf-8-sig")):
                try:
                    UNIT_NAMES[int(r["Radio ID"])] = r["Radio Name"].strip()
                except (KeyError, ValueError):
                    continue
        except OSError:
            pass
    try:
        return UNIT_NAMES.get(int(uid), "")
    except (TypeError, ValueError):
        return ""


def save_unit_name(uid, name):
    """A unit's name into data/radio_ids.csv ("Radio Name,Radio ID"; a new row, or the ID's row renamed; an empty name
    removes it). The codeplug editor's Unit IDs tab writes the same list to the radio"""
    import csv
    global UNIT_NAMES
    uid = int(uid)
    f = home() / "data" / "radio_ids.csv"
    rows = []
    try:
        rows = [r for r in csv.DictReader(open(f, encoding="utf-8-sig")) if r.get("Radio ID")]
    except OSError:
        pass
    rows = [r for r in rows if r["Radio ID"].strip() != str(uid)]
    if name.strip():
        rows.append({"Radio Name": name.strip(), "Radio ID": str(uid)})
    rows.sort(key=lambda r: int(r["Radio ID"]) if r["Radio ID"].strip().isdigit() else 0)
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "w", newline="", encoding="utf-8") as out:
        w = csv.DictWriter(out, fieldnames=["Radio Name", "Radio ID"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    UNIT_NAMES = None       # read again on the next lookup


def tg_name(tg, cc_hz=0):
    global TG_NAMES
    if TG_NAMES is None:
        TG_NAMES = TgNames()
    return TG_NAMES.name(tg, cc_hz)



SETTINGS = {
    # Recording
    "rec_on": True, "rec_dir": "", "rec_mode": "all", "rec_tgs": "", "rec_ch_mode": "all", "rec_chs": "",
    "rec_join": "both", "rec_min_s": 1.0, "rec_tail_s": 2.5, "rec_name": recordings.PATTERN,
    # Calls without audio in calls.csv too; FM calls in the Calls panel and the log; FM calls recorded as well (a WAV
    # only when FM audio reaches the PC). Every kind is logged and recorded to start with
    "log_calls": True, "fm_calls": True, "rec_fm": True,
    # Audio
    "audio_device": "", "audio_buffer_ms": 160,
    # Interface
    "scale": 0, "screen": "normal", "keypad": True, "history": True, "on_top": False,
    # Phase 2
    "p2_on": False, "p2_both": False, "p2_mbe": "",
    # Trunking (dev25): talk groups locked out on the radio, sent again each time it connects (it keeps them in RAM)
    "tg_lockouts": "",
    # Phase 2 (dev25 console): capture the raw signal of every Phase 2 call (armed again after each)
    "p2raw_auto": False,
}
SCREEN_EVERY = {"normal": 0.4, "slow": 2.0, "off": None}


class Settings(dict):
    """The console's options, shared by its windows, kept in console_settings.json"""

    def __init__(self):
        super().__init__(SETTINGS)
        self.path = home() / "console_settings.json"
        try:
            import json
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for k, v in saved.items():
                d = SETTINGS.get(k, None)
                if k not in SETTINGS:
                    continue
                if type(v) is type(d) or (isinstance(d, (int, float)) and not isinstance(d, bool)
                                          and isinstance(v, (int, float)) and not isinstance(v, bool)):
                    self[k] = v
        except (OSError, ValueError):
            pass

    def save(self):
        import json
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(dict(self), indent=1), encoding="utf-8")
        except OSError:
            pass

    def rec_dir(self):
        return Path(self["rec_dir"]) if self["rec_dir"] else home() / "recordings"


def parse_tgs(text):
    """ "30584, 30580-30589 1001" -> a test for talk groups; None for an empty list """
    singles, ranges = set(), []
    for part in str(text).replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                ranges.append((int(a), int(b)))
            else:
                singles.add(int(part))
        except ValueError:
            continue
    if not singles and not ranges:
        return None
    return lambda tg: tg in singles or any(a <= tg <= b for a, b in ranges)


def parse_chs(text):
    """A channel list ("MMR ALL, 73, cfa main") as a test of (number, name), None when empty: numbers match the
    channel number, anything else the channel name (any case)"""
    nums, names = set(), set()
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            nums.add(int(part))
        else:
            names.add(part.lower())
    if not nums and not names:
        return None
    return lambda ch: (ch[0] in nums) or (str(ch[1]).strip().lower() in names)


class Calls:
    """The calls heard, from the radio's view (a P25 trunked call: VOICE; a conventional one: P25 receive) and the
    Phase 2 decoder, with the audio of each: a call ends rec_tail_s after its last audio once it is no longer active.
    Each call goes to the window's history; with recording on (and its talk group passing the filter) its audio goes
    to recordings/<date>/<time>_TG<tg>_<name>.wav, and a line to recordings/calls.csv. Runs in the link thread;
    events go to the window through say()"""

    PRE_S = 1.0      # audio kept from before the radio's view shows the call (the view is read twice a second)

    def __init__(self, settings, say):
        self.st, self.say = settings, say
        self.meta = {}           # kind -> (tg, src, cc_hz) while active
        self.cur = None          # the call in hand
        self.pre = collections.deque()
        self.pre_n = 0
        self.last_audio = 0.0
        self.channel = (0, "")   # (number, name) of the radio's channel, from its view
        self.hz = 0              # its receive frequency
        self.rssi = None         # the signal now (dBm); a call keeps its strongest

    def mark_enc(self, tg=None):
        """The radio found the call in hand encrypted (and left it): no recording is kept, the history says so. tg:
        the talk group the radio named, which must be this call's"""
        if self.cur and (tg is None or int(tg or 0) == self.cur["tg"]):
            self.cur["enc"] = True

    def active(self):
        if "p2" in self.meta:
            return self.meta["p2"]
        if "p1" in self.meta:
            return self.meta["p1"]
        if "dmr" in self.meta:                  # a DMR call the radio plays (conventional or Tier III trunked)
            return self.meta["dmr"]
        return self.meta.get("fm")              # an open squelch on an analog channel: no talk group, no caller

    def kind(self):
        return "P2" if "p2" in self.meta else "P1" if "p1" in self.meta else "DMR" if "dmr" in self.meta else \
            "FM" if "fm" in self.meta else "P1"

    def set_meta(self, kind, active, tg=0, src=0, cc_hz=0):
        def num(x):
            try:
                return int(x or 0)
            except (TypeError, ValueError):
                return 0
        if active:
            self.meta[kind] = (num(tg), num(src), num(cc_hz))
        else:
            self.meta.pop(kind, None)
        self.tick()

    def audio(self, pcm, loud=True):
        now = time.monotonic()
        if loud:
            self.last_audio = now
        if self.cur:
            self.cur["samples"] += len(pcm)
            self.cur["loud"] = self.cur["loud"] or loud
            if self.cur["wav"]:
                self.cur["wav"].writeframes(pcm.tobytes())
        else:
            self.pre.append(pcm)
            self.pre_n += len(pcm)
            while self.pre_n > RATE * self.PRE_S and self.pre:
                self.pre_n -= len(self.pre.popleft())
        self.tick()

    def tick(self):
        now = time.monotonic()
        meta = self.active()
        cur = self.cur
        if cur and meta and meta[0] and meta[0] != cur["tg"]:
            self.end()                       # another talk group on the same channel: a new call
            cur = None
        elif cur and meta and (cur["kind"] == "FM" or self.kind() == "FM") and \
                (cur["kind"], cur["chan"]) != (self.kind(), (self.channel, self.hz)):
            self.end()                       # FM has only its channel to tell calls apart (a scan moves on)
            cur = None
        if cur:
            if meta and meta[1] and not cur["src"]:
                cur["src"] = meta[1]
            if meta:
                cur["t_meta"] = now
                if self.rssi is not None:
                    cur["rssi"] = self.rssi if cur["rssi"] is None else max(cur["rssi"], self.rssi)
            elif now - max(self.last_audio, cur["t_meta"]) > self.st["rec_tail_s"]:
                self.end()
        elif meta:
            self.begin(meta, now)

    def wanted(self, tg, ch=None):
        """Whether a call is recorded: the talk group rule and the channel rule (each all / only / except a list),
        both of them ("both") or either one ("either"); a rule on "all" has no say"""
        ch = ch or self.channel

        def rule(mode, test, x):
            if mode == "only":
                return bool(test and test(x))
            if mode == "except":
                return not (test and test(x))
            return None
        says = [r for r in (rule(self.st["rec_mode"], parse_tgs(self.st["rec_tgs"]), tg),
                            rule(self.st["rec_ch_mode"], parse_chs(self.st["rec_chs"]), ch)) if r is not None]
        if not says:
            return True
        return any(says) if self.st["rec_join"] == "either" else all(says)

    def begin(self, meta, now):
        tg, src, cc = meta
        name = tg_name(tg, cc) if tg else ""
        cur = {"tg": tg, "src": src, "cc": cc, "name": name, "start": time.time(), "t_meta": now, "samples": 0,
               "wav": None, "file": "", "kind": self.kind(), "ch": self.channel[1],
               "enc": False, "t0": now, "chan": (self.channel, self.hz), "hz": self.hz, "rssi": self.rssi,
               "loud": now - self.last_audio < self.PRE_S}
        fm = cur["kind"] == "FM"
        if self.st["rec_on"] and (self.st["rec_fm"] or not fm) and self.wanted(tg):
            try:
                import wave
                day = self.st.rec_dir() / time.strftime("%Y-%m-%d")
                day.mkdir(parents=True, exist_ok=True)
                short = recordings.safe(self.channel[1] if fm else name.split(" [")[0], 24)
                what = "FM" if fm else f"TG{tg}"
                path = recordings.unique(day / f"{time.strftime('%H%M%S')}_{what}{'_' + short if short else ''}.wav")
                w = wave.open(str(path), "wb")
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                cur["wav"], cur["file"] = w, str(path)
            except OSError as e:
                self.say(rec=f"recording failed: {e}")
        if now - self.last_audio < self.PRE_S:   # the audio that came before the view showed the call
            for pcm in self.pre:
                cur["samples"] += len(pcm)
                if cur["wav"]:
                    cur["wav"].writeframes(pcm.tobytes())
        self.pre.clear()
        self.pre_n = 0
        self.cur = cur
        self.say(call_start={k: cur[k] for k in ("tg", "src", "name", "kind", "ch")}, recording=bool(cur["wav"]))

    def end(self):
        cur, self.cur = self.cur, None
        if not cur:
            return
        secs = cur["samples"] / RATE
        if cur["kind"] == "FM" or not cur["samples"]:
            # How long the squelch was open, as far as the view (twice a second) tells: the audio has the silent tail
            # in it, and without the speaker tap there is none
            secs = max(0.5, cur["t_meta"] - cur["t0"])
        if cur["wav"]:
            cur["wav"].close()
            # Silence only (FM: the radio plays FM on its own speaker path, which the cable does not carry) keeps no WAV
            cur["silent"] = not cur["loud"] and not cur["enc"]
            if secs < self.st["rec_min_s"] or cur["enc"] or cur["silent"]:
                try:
                    os_remove(cur["file"])
                except OSError:
                    pass
                cur["file"] = ""
        src = cur["src"]
        row = {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cur["start"])), "tg": cur["tg"],
               "name": cur["name"], "src": src or "", "who": unit_name(src) if src else "", "secs": round(secs, 1),
               "kind": cur["kind"], "file": cur["file"], "channel": cur["ch"], "enc": cur["enc"],
               "mhz": f"{cur['hz'] / 1e6:.4f}" if cur["hz"] else "",
               "rssi": "" if cur["rssi"] is None else cur["rssi"], "silent": cur.get("silent", False)}
        if cur["file"]:
            try:                             # the name pattern (Settings > Recording): the talker is known by now
                old = Path(cur["file"])
                new = old.with_name(recordings.file_stem(self.st["rec_name"], row) + ".wav")
                if new != old and self.st["rec_name"] != recordings.PATTERN:
                    new = recordings.unique(new)
                    old.rename(new)
                    row["file"] = str(new)
            except OSError:
                pass
        if cur["file"] or self.st["log_calls"]:
            try:
                self.st.rec_dir().mkdir(parents=True, exist_ok=True)
                recordings.add_row(self.st.rec_dir(), row)
            except OSError as e:
                self.say(rec=f"calls.csv not written ({e}): is it open in Excel?")
        self.say(call_end=row, recording=False)

    def close(self):
        self.meta.clear()
        self.end()


def os_remove(path):
    import os
    os.remove(path)


def load_p2():
    """tools/p25p2's decoder (p2pc.py) and its voice (ambe.py, p2mbe.dll), or an error text"""
    for d in (Path(__file__).resolve().parent / "p25p2", ROOT / "tools/p25p2", BUNDLE / "p25p2", home() / "p25p2"):
        if (d / "p2pc.py").is_file():
            if str(d) not in sys.path:
                sys.path.insert(0, str(d))
            try:
                import p2pc
                return p2pc
            except Exception as e:           # noqa: BLE001
                return f"the Phase 2 decoder did not load: {e}"
    return "the Phase 2 decoder (tools/p25p2/p2pc.py) is not beside the console"


class Phase2:
    """The radio's Phase 2 slot tap (debug command 0x61, the Phase 2 firmware) through p2pc's decoder: speech out
    through push(), calls through Calls.set_meta("p2", ...), events into the trunk log"""

    def __init__(self, link, p2pc):
        self.link, self.p2pc = link, p2pc
        self.dec = self.seed = None
        self.t_status = 0.0
        self.voice_at = 0.0
        self.voice = p2pc.Voice(False, None, link.settings["p2_mbe"] or None)
        self.voice.np = link.np
        self.voice.player = self             # Voice.frame pushes the speech here

    def push(self, pcm):
        self.voice_at = time.monotonic()
        self.link.out(pcm)

    def log(self, text):
        if self.link.log:
            self.link.log.write("P2 " + text)
        self.link.say(p2=text)

    def step(self, now):
        dl, p = self.link.dl, self.p2pc
        if now - self.t_status > 1.0:
            self.t_status = now
            _, r = dl.request(p.CMD_P2_TAP, bytes([p.TAP_STATUS]))
            on, slot, wacn, sysid, nac, hz, tg, written, dropped = struct.unpack_from("<BBIHHIHII", r)
            if on and (wacn, sysid, nac) != self.seed and wacn < (1 << 20):
                self.seed = (wacn, sysid, nac)
                self.dec = p.Decoder(wacn, sysid, nac, None if self.link.settings["p2_both"] else slot,
                                     out=self.log, voice=self.voice)
                self.log(f"system WACN {wacn:05X} sysid {sysid:03X} NAC {nac:03X}; {hz / 1e6:.5f} MHz slot {slot}, "
                         f"talk group {tg}")
        _, r = dl.request(p.CMD_P2_TAP, bytes([p.TAP_READ]))
        written, dropped, n = struct.unpack_from("<IIB", r)
        o = 9
        for _ in range(n):
            seq, pos, errs = struct.unpack_from("<IBb", r, o)
            if self.dec:
                self.dec.slot(p.unpack(r[o + 6:o + 6 + 45]), pos)
            o += p.REC
        live = [c for c in (self.dec.calls.values() if self.dec else ()) if c.get("live")]
        cc = (self.link.log.last or {}).get("p25t.cc_hz", 0) if self.link.log else 0
        if live:
            self.link.calls.set_meta("p2", True, live[0]["tg"], live[0]["src"], cc)
        else:
            self.link.calls.set_meta("p2", False)
        return n

    def stop(self):
        try:
            self.link.dl.request(self.p2pc.CMD_P2_TAP, bytes([self.p2pc.TAP_STOP]))
        except Exception:                    # noqa: BLE001
            pass
        self.link.calls.set_meta("p2", False)
        self.voice.close()


# The radio's Phase 2 counters in one line (p25p2.sum, r15-trunk-dev22): their names in order
P2_SUM = ("on", "voice", "starts", "tap_fail", "syncs", "slots", "sf_known", "isch_bad", "lost", "ours", "duid_bad", "v4",
          "v2", "frames", "enc_frames", "mac_ok", "mac_rs", "mac_crc", "ptt", "end", "idle", "calls", "played", "drops")


# The tap's stall watch in one line (p25p2.tap, r15-trunk-dev31): counters, the last stalled visit's tap and registers
P2_TAP = ("stalls", "rearms", "rearm_ok", "gap_max", "stall_ms", "voice_ms", "voice_halves", "s_halves", "s_overruns",
          "s_no_half", "s_sys_ints", "s_sys_stuck", "s_flags", "s_mode", "s_mask", "s_list", "s_audio", "s_sw", "s_l2",
          "a_flags", "a_mode", "a_mask", "a_audio", "a_l2")


def p2_sum(text):
    """p25p2.sum as a dict, {} when absent"""
    try:
        return dict(zip(P2_SUM, (int(x) for x in str(text).split(","))))
    except (TypeError, ValueError):
        return {}


class TrunkLog:
    """Every change of the trunking state into a log file, and the latest view as JSON next to it, so a tool can follow
    the radio while this window holds the port (logs/ beside this script, or OPEN25_HOME/logs)"""

    def __init__(self, port):
        import json
        import os
        self.json = json
        self.dir = home() / "logs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"trunk-{port}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        self.latest = self.dir / f"trunk-{port}-latest.json"
        self.f = open(self.path, "a", buffering=1, encoding="utf-8")
        self.last = {}
        self.t0 = time.time()
        self.call_t = None
        self.call_frames = None
        self.call_p2 = {}
        self.call_tap = ""
        self.write("log started")

    def write(self, text):
        self.f.write(f"{time.strftime('%H:%M:%S')} {text}\n")

    def feed(self, v):
        cur = {k: str(v.get(k, "")) for k in TRUNK_EVENTS}
        last = self.last
        if last:
            if cur["p25t.state"] != last["p25t.state"]:
                st = {"0": "off", "1": "HUNT", "2": "CONTROL", "3": "VOICE"}.get(cur["p25t.state"], cur["p25t.state"])
                extra = ""
                if cur["p25t.state"] == "3":
                    self.call_t = time.time()
                    extra = (f" TG {cur['p25t.tg']} {tg_name(cur['p25t.tg'], cur['p25t.cc_hz'])} on "
                             f"{int(cur['p25t.voice_hz'] or 0) / 1e6:.5f}")
                    src = v.get("p25t.src")
                    if src and str(src) != "0":
                        extra += f" from {src} {unit_name(src)}"
                elif last["p25t.state"] == "3" and self.call_t:
                    extra = (f" (call {time.time() - self.call_t:.1f} s, frames "
                             f"{int(cur['p25v.frames'] or 0) - int(self.call_frames or 0)})")
                    p2 = p2_sum(v.get("p25p2.sum"))
                    if p2 and self.call_p2 and (p2["slots"] != self.call_p2.get("slots") or
                                               p2["syncs"] != self.call_p2.get("syncs")):  # the receiver ran this call
                        d = {k: p2[k] - self.call_p2.get(k, 0) for k in P2_SUM[2:]}
                        # a Phase 2 visit: did the receiver lock, find its place, hear our slot, play?
                        extra += (f" P2: locks {d['syncs']} lost {d['lost']} slots {d['slots']} placed {d['sf_known']} "
                                  f"ours {d['ours']} isch_bad {d['isch_bad']} duid_bad {d['duid_bad']} voice "
                                  f"{d['v4']}+{d['v2']} frames {d['frames']} enc {d['enc_frames']} played {d['played']} "
                                  f"mac {d['mac_ok']}/{d['mac_ok'] + d['mac_rs'] + d['mac_crc']} ptt {d['ptt']} "
                                  f"end {d['end']} tap_fail {d['tap_fail']}")
                        tap = str(v.get("p25p2.tap") or "")
                        if tap and tap != self.call_tap:  # dev31: the stall watch saw this visit
                            extra += " tap " + " ".join(f"{k}={x}" for k, x in zip(P2_TAP, tap.split(",")))
                if cur["p25t.state"] == "3":
                    self.call_frames = cur["p25v.frames"]
                    self.call_p2 = p2_sum(v.get("p25p2.sum"))
                    self.call_tap = str(v.get("p25p2.tap") or "")
                self.write(f"{st}{extra}")
            if cur["p25t.cc_hz"] != last["p25t.cc_hz"] or cur["p25t.site"] != last["p25t.site"]:
                self.write(f"control channel {int(cur['p25t.cc_hz'] or 0) / 1e6:.5f} site {v.get('p25t.rfss')}-"
                           f"{cur['p25t.site']} NAC {int(v.get('p25t.nac') or 0):03X} RSSI {v.get('rssi_dbm')}")
            for k, label in (("p25t.no_iden", "grant dropped: channel plan not known yet"),
                             ("p25t.cc_lost", "control channel lost"), ("p25t.voice_lost", "voice lost"),
                             ("p25t.wrong_sys", "wrong system on control channel")):
                if cur[k] != last[k]:
                    self.write(f"{label} (count {cur[k]})")
            if cur["p25t.refused_tg"] != last["p25t.refused_tg"] and cur["p25t.refused_tg"] not in ("", "0"):
                self.write(f"refused TG {cur['p25t.refused_tg']} {tg_name(cur['p25t.refused_tg'], cur['p25t.cc_hz'])}: "
                           f"{REFUSE.get(str(v.get('p25t.refused')), v.get('p25t.refused'))}")
        else:
            self.write("first view: " + " ".join(f"{k}={cur[k]}" for k in TRUNK_EVENTS))
        self.last = cur
        try:
            snap = dict(v)
            snap["_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
            tmp = self.latest.with_suffix(".tmp")
            tmp.write_text(self.json.dumps(snap), encoding="utf-8")
            tmp.replace(self.latest)
        except OSError:
            pass

    def close(self):
        self.write("log closed")
        self.f.close()


class ScanOptions:
    """dev25: the radio's own scan settings. Priority: a zone scan goes back to the channel it started on after every
    two others. Listen time: how long each channel with nothing on it is listened to (a trunked channel has its own,
    longer stop). Resume: when the scan moves on from a signal"""
    RESUME = ["after the hold time", "when the signal ends", "never (stop on the first signal)"]

    def __init__(self, console):
        self.c = console
        w = self.w = tk.Toplevel(console.win)
        w.title("Scan options (on the radio)")
        self.v = {"scan_dwell_ms": tk.IntVar(value=150), "scan_priority": tk.BooleanVar(),
                  "scan_resume": tk.StringVar(value=self.RESUME[1]), "scan_hold_s": tk.IntVar(value=5),
                  "scan_delay_ms": tk.IntVar(value=2000)}
        rows = [("Listen time per channel (ms)", tk.Spinbox(w, from_=50, to=1000, increment=25, width=8,
                                                           textvariable=self.v["scan_dwell_ms"])),
                ("Priority: back to the start channel after every two others",
                 tk.Checkbutton(w, variable=self.v["scan_priority"])),
                ("Move on", ttk.Combobox(w, values=self.RESUME, state="readonly", width=30,
                                         textvariable=self.v["scan_resume"])),
                ("Hold time on a signal (s, with 'after the hold time')",
                 tk.Spinbox(w, from_=1, to=60, width=8, textvariable=self.v["scan_hold_s"])),
                ("Wait after a signal ends (ms)", tk.Spinbox(w, from_=0, to=10000, increment=250, width=8,
                                                             textvariable=self.v["scan_delay_ms"]))]
        for i, (label, widget) in enumerate(rows):
            tk.Label(w, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=3)
            widget.grid(row=i, column=1, sticky="w", padx=8, pady=3)
        self.state = tk.Label(w, text="reading the radio...")
        self.state.grid(row=len(rows), column=0, columnspan=2, sticky="w", padx=8)
        tk.Button(w, text="Apply to the radio", command=self.apply).grid(row=len(rows) + 1, column=0, sticky="w",
                                                                         padx=8, pady=8)
        tk.Button(w, text="Close", command=w.destroy).grid(row=len(rows) + 1, column=1, sticky="e", padx=8, pady=8)

    def fill(self, opts):
        if not self.w.winfo_exists():
            return
        for k, val in opts.items():
            if k == "scan_resume":
                self.v[k].set(self.RESUME[val] if 0 <= val < 3 else self.RESUME[1])
            elif k == "scan_priority":
                self.v[k].set(bool(val))
            else:
                self.v[k].set(val)
        self.state.configure(text="as the radio has them")

    def apply(self):
        try:
            vals = {"scan_dwell_ms": max(50, min(1000, int(self.v["scan_dwell_ms"].get()))),
                    "scan_priority": int(bool(self.v["scan_priority"].get())),
                    "scan_resume": self.RESUME.index(self.v["scan_resume"].get()),
                    "scan_hold_s": max(1, min(60, int(self.v["scan_hold_s"].get()))),
                    "scan_delay_ms": max(0, min(10000, int(self.v["scan_delay_ms"].get())))}
        except (ValueError, tk.TclError):
            self.state.configure(text="numbers only")
            return
        if not self.c.link:
            self.state.configure(text="not connected")
            return
        self.state.configure(text="writing...")
        self.c.link.keys.put(("cmd", "scan_opts", vals))


class Link(threading.Thread):
    """The only user of the serial port: keys first, then the speaker, the screen and the status in turn"""

    def __init__(self, rd, port, player, frames, status, settings=None):
        super().__init__(daemon=True)
        self.settings = settings if settings is not None else Settings()
        self.calls = Calls(self.settings, self.say)
        self.p2 = None
        self.p2_off = None        # why Phase 2 decode is unavailable (said once)
        self.rd = rd
        self.port = port
        self.player = player
        self.frames = frames
        self.status = status
        self.keys = queue.Queue()
        self.stop = threading.Event()
        self.dual_mark = None             # dual watch's other channel: (zone, position, name)
        self.tap = player is not None
        try:
            import numpy as np
            self.np = np
        except ImportError:
            self.np = None
        self.log = None
        self.mot_on_at = None     # when this window last turned the Motorola grants on
        self.mot_strikes = 0      # restarts soon after turning them on: two, and they stay off

    def say(self, **kv):
        self.status.put(kv)

    def run(self):
        while not self.stop.is_set():
            self.dl = None
            try:
                self.dl = self.rd.DebugLink(self.port, timeout=1.5)
                self.say(link=f"connected on {self.port}", ok=True)
                if self.log is None:
                    self.log = TrunkLog(self.port)
                    self.say(logfile=str(self.log.path))
                self.loop()
            except Exception as e:            # the radio restarted, the cable came out, the port is taken: try again
                text = str(e)
                if "Access is denied" in text or "PermissionError" in text or "in use" in text.lower():
                    text = (f"{self.port} is in use by another program (another console, the CPS, the flasher). "
                            "Close it; this window connects by itself once the port is free")
                elif "no answer" in text:
                    text = f"no radio answers on {self.port} (radio off, wrong port, or stock firmware): trying again"
                self.say(link=text, ok=False)
                self.stop.wait(3)
            finally:
                try:
                    self.dl.s.close()
                except Exception:
                    pass
        self.calls.close()
        if self.log:
            self.log.close()
        self.say(link=f"disconnected from {self.port}", ok=False)

    def loop(self):
        rd = self.rd
        next_shot = next_view = 0.0
        if self.tap:
            try:
                self.dl.request(CMD_SPK_TAP, bytes([TAP_START]))
                self.say(audio="speaker tap on")
            except rd.DebugLinkError:
                self.tap = False
                self.say(audio="no audio: the radio needs firmware dev53 (Console > Install or update firmware)")
        expect = None
        self.scan = None
        self.audio_at = 0.0
        self.next_patch = 0.0
        self.patches = {}
        self.mot_enable()
        self.tg_sync()
        self.apx = None
        try:
            self.apx_permit()
        except Exception as e:              # noqa: BLE001
            self.say(audio=f"talk permit setting: {e}")
        if self.settings.get("p2raw_auto"):
            self.command("p2raw_arm")
        while not self.stop.is_set():
            while not self.keys.empty():
                item = self.keys.get_nowait()
                if item[0] == "cmd":
                    self.command(*item[1:])
                else:
                    self.dl.key(*item)
                next_shot = 0.0
            if self.tap:
                expect = self.read_audio(expect)
            self.phase2_step()
            self.p2raw_step()
            self.calls.tick()
            now = time.monotonic()
            if self.scan:
                self.calls.set_meta("fm", False)    # the view isn't read during a P25 scan
                self.scan_step(now)
                if now >= next_shot:            # the screen more slowly while scanning: the link is busy
                    info, data, _ = self.dl.screenshot(tries=1)
                    w, h, rows = rd.to_rgb(info, data, crop=True)
                    self.frames.put((w, h, b"".join(rows)))
                    next_shot = time.monotonic() + 1.5
                continue
            every = SCREEN_EVERY.get(self.settings["screen"], 0.4)
            if every is None and now >= next_shot:
                next_shot = now + 1.0         # the screen is off (Settings > Interface): the cable is all audio
            if now >= next_shot and now - self.audio_at < 1.5:
                # A screenshot holds the cable for a good part of a second, longer than the radio's audio ring
                # (640 ms): while a call plays the screen waits, so the speech isn't cut
                next_shot = now + 0.3
            elif now >= next_shot:
                info, data, _ = self.dl.screenshot(tries=2)
                w, h, rows = rd.to_rgb(info, data, crop=True)
                self.frames.put((w, h, b"".join(rows)))
                next_shot = time.monotonic() + every    # from the end of the read: the link gets time for the rest
            elif now >= self.next_patch and now - self.audio_at >= 1.5:
                self.next_patch = now + 10.0
                self.patch_poll()
                if self.apx is not None and self.keys.empty():      # it may have been changed in the radio's menu
                    self.command("apx_permit")
                self.probe_poll()
                self.scan_act_poll()
                self.cand_poll()
            elif now >= next_view:
                # DMR call state only while on a DMR channel (two more sections each read)
                v = self.dl.view(["core", "channel", "p25", "p25_trunk"] +
                                 (["dmr", "dmr_call"] if getattr(self, "dmr_ch", False) else []))
                self.dmr_ch = str(v.get("ch.mode")) == "dmr"
                if self.log:
                    self.log.feed(v)
                self.call_meta(v)
                self.say(view=v)
                next_view = now + 0.5
            else:
                time.sleep(0.03)
        if self.tap:
            try:
                self.dl.request(CMD_SPK_TAP, bytes([TAP_STOP]))
            except Exception:
                pass
        if self.p2:
            self.p2.stop()
            self.p2 = None

    def out(self, pcm):
        """Speech to the PC speaker and the call recorder. The speaker tap streams all the time, silence too: only a
        block with sound in it counts as audio (the screen waits for it, a call lasts while it comes)"""
        if self.player:
            self.player.push(pcm)
        loud = len(pcm) > 0 and int(self.np.abs(pcm.astype(self.np.int32)).max()) > QUIET
        if loud:
            self.audio_at = time.monotonic()    # audio flowing: the screen waits (see loop)
        self.calls.audio(pcm, loud)

    PROBE_SECTION = 39      # the t3_probe view section (after nxdn)
    SCAN_ACT_SECTION = 40   # the scan's activity log and birdie skips
    CAND_SECTION = 41       # the LCN probe's per-candidate diagnostics, a page each read

    def cand_poll(self):
        """What each candidate frequency carried while the LCN probe tried it, into
        data/t3_candidates.csv (rewritten each time; the counts run from the radio's start or channel change)"""
        if getattr(self, "cand_off", False):
            return
        rows, pages, page = {}, 1, 0
        try:
            while page < pages and page < 12:
                _, _, kv = self.dl.view_section(self.CAND_SECTION)
                if kv.get("section") != "t3_cand":
                    self.cand_off = True
                    return
                pages = int(kv.get("t3c.pages", 1) or 1)
                for k, v in kv.items():
                    if k.startswith("t3c.") and k[4:].isdigit():
                        rows[int(k[4:])] = str(v).split(":")
                page += 1
        except Exception:                   # noqa: BLE001
            self.cand_off = True
            return
        if not any(len(r) == 10 and r[1].isdigit() and int(r[1]) for r in rows.values()):
            return
        import csv
        d = home() / "data"
        d.mkdir(parents=True, exist_ok=True)
        try:
            with open(d / "t3_candidates.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["row", "MHz", "tries", "quiet", "bursts on slot", "voice", "other slot",
                            "other colour code", "LCs (not the call's)", "last FLCO", "last LC destination", "read at"])
                at = time.strftime("%Y-%m-%d %H:%M:%S")
                for i in sorted(rows):
                    r = rows[i]
                    if len(r) == 10:
                        w.writerow([i, f"{int(r[0]) / 10000:.4f}"] + r[1:] + [at])
        except OSError:
            pass

    def scan_act_poll(self):
        """The radio's scan activity log, for Radio > Scan activity. An older firmware: asked once"""
        if getattr(self, "scan_act_off", False):
            return
        try:
            _, _, kv = self.dl.view_section(self.SCAN_ACT_SECTION)
        except Exception:                   # noqa: BLE001
            self.scan_act_off = True
            return
        if kv.get("section") != "scan_act":
            self.scan_act_off = True
            return
        rows = []
        for i in range(int(kv.get("scan_act.n", 0) or 0)):
            parts = str(kv.get(f"scan_act.{i}", "")).split(":", 4)
            if len(parts) == 5 and all(x.isdigit() for x in parts[:4]):
                ch, hits, ago, held = (int(x) for x in parts[:4])
                rows.append((ch, parts[4], hits, held, ago))
        self.say(scan_act={"rows": rows, "birdies": int(kv.get("scan_act.birdies", 0) or 0),
                           "birdie_total": int(kv.get("scan_act.birdie_total", 0) or 0), "at": time.time()})

    def probe_poll(self):
        """The channels the radio's LCN probe found on a DMR trunked system, added to
        data/t3_probe_found.json ({lcn: hz}) for the codeplug editor's "Add found channels". An older firmware has no
        such section: asked once"""
        if getattr(self, "probe_off", False):
            return
        try:
            _, _, kv = self.dl.view_section(self.PROBE_SECTION)
        except Exception:                   # noqa: BLE001
            self.probe_off = True
            return
        if kv.get("section") != "t3_probe":
            self.probe_off = True
            return
        found = {}
        for item in str(kv.get("t3.probe_map", "")).split(","):
            lcn, _, f = item.partition(":")
            if lcn.strip().isdigit() and f.strip().isdigit():
                found[int(lcn)] = int(f) * 100
        if not found:
            return
        import json
        import os
        d = home() / "data"
        d.mkdir(parents=True, exist_ok=True)
        path = str(d / "t3_probe_found.json")
        try:
            have = {int(k): v for k, v in json.load(open(path, encoding="utf-8")).items()}
        except (OSError, ValueError):
            have = {}
        if all(have.get(k) == v for k, v in found.items()):
            return
        have.update(found)
        try:
            json.dump({str(k): v for k, v in sorted(have.items())}, open(path, "w", encoding="utf-8"), indent=1)
        except OSError:
            return
        self.say(probe=len(have))

    def call_meta(self, v):
        """A call in the radio's view: trunked (the follower on a voice channel) or conventional (P25 received)"""
        try:
            self.calls.channel = (int(v.get("channel_number") or 0), str(v.get("channel_name") or ""))
        except (TypeError, ValueError):
            pass
        try:
            self.calls.hz = int(v.get("ch.rx_hz") or 0)
            self.calls.rssi = int(v["rssi_dbm"]) if v.get("rssi_dbm") not in (None, "") else None
        except (TypeError, ValueError):
            self.calls.hz, self.calls.rssi = 0, None
        if not self.calls.channel[0] and self.calls.hz:     # the VFO has no channel name
            self.calls.channel = (0, f"{self.calls.hz / 1e6:.4f} MHz")
        # FM (and AM airband): the squelch open on an analog channel. Held open by hand (monitor, squelch 0) or a
        # broadcast station playing is not a call
        self.calls.set_meta("fm", bool(self.settings["fm_calls"]) and str(v.get("ch.mode")) == "fm" and
                            str(v.get("state")) == "rx" and str(v.get("monitor", "0")) == "0" and
                            str(v.get("squelch", "1")) != "0" and str(v.get("bcast", "0")) == "0")
        if str(v.get("p25t.on")) == "1":
            active = str(v.get("p25t.state")) == "3"
            src = v.get("p25.src") if str(v.get("p25.src", "0")) != "0" else v.get("p25t.src")
            # dev35: the follower says when its voice channel is a TDMA slot. With the PC decoder off (the default:
            # the radio plays Phase 2 itself) the call is named Phase 2 from that; with it on, the decoder names it
            p2_slot = str(v.get("p25t.slot")) in ("0", "1")
            if p2_slot and self.p2 is None:
                self.calls.set_meta("p1", False)
                self.calls.set_meta("p2", active, v.get("p25t.tg"), v.get("p25t.src"), v.get("p25t.cc_hz"))
            else:
                if self.p2 is None:
                    self.calls.set_meta("p2", False)
                self.calls.set_meta("p1", active, v.get("p25t.tg"), src, v.get("p25t.cc_hz"))
        else:
            active = str(v.get("p25.rx")) == "1"
            self.calls.set_meta("p1", active, v.get("p25.dst"), v.get("p25.src"))
        skips = v.get("p25t.enc_skip")
        if str(v.get("p25t.state")) == "3" and (str(v.get("p25t.enc")) == "1" or str(v.get("p25.enc")) == "1"):
            self.calls.mark_enc(v.get("p25t.tg"))       # on the voice channel, the call says it is encrypted
        elif str(v.get("p25t.on")) != "1" and str(v.get("p25.enc")) == "1":
            self.calls.mark_enc(v.get("p25.dst"))       # conventional
        if skips is not None:
            if getattr(self, "_enc_skip", None) is not None and str(skips) != self._enc_skip:
                try:                                    # the follower left a call for its encryption since the last
                    self.calls.mark_enc(int(v.get("p25t.refused_tg") or 0))     # look: if it was this call's group
                except (TypeError, ValueError):
                    pass
            self._enc_skip = str(skips)
        # DMR: a call the radio plays (dmr.state rx; rx_other is a call it doesn't listen to). Tier III follows too
        if "dmr.state" in v or "dmr" in self.calls.meta:
            playing = str(v.get("dmr.state")) == "rx"
            self.calls.set_meta("dmr", playing, v.get("call.dst"), v.get("call.src"))
            if playing and str(v.get("call.encrypted")) == "1":
                self.calls.mark_enc(v.get("call.dst"))

    def phase2_step(self):
        """Phase 2 decode on the PC while the settings say so and the firmware has the slot tap"""
        if not self.settings["p2_on"]:
            if self.p2:
                self.p2.stop()
                self.p2 = None
                self.say(p2="decode off")
            self.p2_off = None
            return
        if self.p2 is None:
            if self.p2_off:
                return
            p2pc = load_p2()
            if isinstance(p2pc, str):
                self.p2_off = p2pc
            else:
                try:
                    self.dl.request(p2pc.CMD_P2_TAP, bytes([p2pc.TAP_STATUS]))
                    self.p2 = Phase2(self, p2pc)
                    self.say(p2="decode on: waiting for a two-slot voice channel")
                except self.rd.DebugLinkError:
                    self.p2_off = ("this firmware has no Phase 2 slot tap: PC decode needs the Phase 2 build "
                                   "(r15-trunk-dev16-p2 or later)")
                except Exception as e:       # noqa: BLE001 - the voice library is missing, ...
                    self.p2_off = f"unavailable: {e}"
            if self.p2_off:
                self.say(p2=self.p2_off)
                if self.log:
                    self.log.write("Phase 2: " + self.p2_off)
                return
        try:
            self.p2.step(time.monotonic())
        except self.rd.DebugLinkError as e:
            self.say(p2=f"tap error: {e}")

    def patch_poll(self):
        """The radio's Motorola regroup table (command 0x62): each change into the log, with talk group names"""
        try:
            _, rep = self.dl.request(CMD_P25_MOT, bytes([0]))
        except Exception:                   # noqa: BLE001 - older firmware: no table
            return
        table = {}
        at = 17
        while at + 14 <= len(rep):
            sg = struct.unpack_from("<H", rep, at)[0]
            mem = [g for g in struct.unpack_from("<6H", rep, at + 2) if g]
            if sg and mem:                  # a supergroup with no member talk groups yet is not a patch
                table[sg] = table.get(sg, ()) + tuple(mem)      # over six talk groups: several rows (dev36)
            at += 14
        if table != self.patches and self.log:
            cc = (self.log.last or {}).get("p25t.cc_hz", 0)
            for sg, mem in sorted(table.items()):
                if self.patches.get(sg) != mem:
                    self.log.write(f"patch {sg} = " + " + ".join(f"{g} {tg_name(g, cc)}" for g in mem))
            for sg in sorted(set(self.patches) - set(table)):
                self.log.write(f"patch {sg} removed")
        self.patches = table
        if table:
            self.say(patches=table)

    def mot_enable(self):
        """Turn the radio's Motorola grant decode on (it starts off on every restart). A restart within two minutes
        of turning it on counts as a strike; after two, it is left off"""
        now = time.monotonic()
        if self.mot_on_at is not None and now - self.mot_on_at < 120:
            self.mot_strikes += 1
            if self.log:
                self.log.write(f"radio restarted {now - self.mot_on_at:.0f} s after Motorola grants on "
                               f"(strike {self.mot_strikes})")
        if self.mot_strikes >= 2:
            self.say(audio="Motorola grants left OFF: the radio restarted twice soon after they went on")
            return
        try:
            _, rep = self.dl.request(CMD_P25_MOT, bytes([1]))
            self.mot_on_at = now
            if self.log:
                self.log.write(f"Motorola grants on ({'on' if rep and rep[0] else 'refused'})")
        except self.rd.DebugLinkError:
            if self.log:
                self.log.write("Motorola grants: this firmware has no switch (needs r15-trunk-dev13)")

    # --- P25 scan: the VFO in P25 mode, any NAC and any talk group, stepped over a range. A step that decodes P25
    # frames is reported with its NAC, talk group and source from the call's link control; with hold on, a step with
    # a call on it stays until the call has been quiet for a while, so it is heard

    # --- dev24: the raw Phase 2 capture (p2_tap.h P2_TAP_RAW_ARM / P2_TAP_RAW) ---

    def p2raw_step(self):
        """While a capture is armed: ask the radio once a second; when it holds the samples, read them out (about 100
        requests) and save them as a WAV with the system's seed beside it"""
        cap = getattr(self, "p2raw", None)
        now = time.monotonic()
        if not cap or now - cap["t"] < 1.0:
            return
        cap["t"] = now
        try:
            _, r = self.dl.request(0x61, bytes([5]) + struct.pack("<I", 0))
        except self.rd.DebugLinkError:
            self.p2raw = None
            self.say(p2="raw capture: this firmware has none (needs r15-trunk-dev24)")
            return
        # The reply after its status byte (p2_tap.h P2_TAP_RAW): state, n, slot, wacn, sysid, nac, voice_hz, tg,
        # offset u32, count u8, then count samples
        state, n, slot, wacn, sysid, nac, hz, tg = struct.unpack_from("<BHBIHHIH", r, 0)
        if state != 3:
            if state != cap.get("state"):
                cap["state"] = state
                self.say(p2={1: "raw capture armed: waiting for a Phase 2 call", 2: "raw capture: taking samples"}
                         .get(state, f"raw capture state {state}"))
            return
        samples = []
        while len(samples) < n:
            _, r = self.dl.request(0x61, bytes([5]) + struct.pack("<I", len(samples)))
            count = r[22]
            if not count:
                break
            samples += struct.unpack_from(f"<{count}h", r, 23)
        self.p2raw = None
        if self.settings.get("p2raw_auto"):         # keep capturing: armed again for the next Phase 2 call
            try:
                self.dl.request(0x61, bytes([4]))
                self.p2raw = {"t": 0.0, "state": None}
            except self.rd.DebugLinkError:
                pass
        try:
            import json
            import wave
            d = home() / "recordings" / "p2raw"
            d.mkdir(parents=True, exist_ok=True)
            stem = d / f"{time.strftime('%Y%m%d-%H%M%S')}_TG{tg}_slot{slot}"
            with wave.open(str(stem) + ".wav", "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
            info = {"wacn": f"{wacn:05X}", "sysid": f"{sysid:03X}", "nac": f"{nac:03X}", "slot": slot,
                    "voice_hz": hz, "tg": tg, "samples": len(samples), "rate": RATE,
                    "replay": f"python tools/p25p2/p2pc.py --replay {stem.name}.wav --tap --seed "
                              f"{wacn:05X},{sysid:03X},{nac:03X} --slot {slot}"}
            Path(str(stem) + ".json").write_text(json.dumps(info, indent=1), encoding="utf-8")
            self.say(p2=f"raw capture saved: {stem.name}.wav ({len(samples) / RATE:.1f} s, TG {tg})")
            if self.log:
                self.log.write(f"P2 raw capture {stem.name}.wav: {len(samples)} samples, TG {tg}, slot {slot}, "
                               f"{hz / 1e6:.5f} MHz, seed {wacn:05X},{sysid:03X},{nac:03X}")
        except OSError as e:
            self.say(p2=f"raw capture not saved: {e}")

    # --- dev25: talk group lockout and hold (tg_ctl.h) ---

    def tg_request(self, op, tg=0):
        """One DL_CMD_TG operation; the radio's state after it: (held, last, [locked out]), or None (older firmware)"""
        try:
            _, r = self.dl.request(CMD_TG, struct.pack("<BH", op, tg))
        except self.rd.DebugLinkError as e:
            if getattr(e, "status", None) == 2:     # refused: no trunked call yet, or the lockout list is full
                self.say(audio="the radio refused: no trunked call yet, or 16 talk groups locked out already")
                return self.tg_request(TG_LIST)
            return None
        # The reply after its status byte: held u16, last u16, n u8, n x tg u16
        held, last, n = struct.unpack_from("<HHB", r, 0)
        return held, last, list(struct.unpack_from(f"<{n}H", r, 5))

    def tg_sync(self):
        """On connect: the console's lockout list into the radio (which forgets it when switched off)"""
        tgs = [int(x) for x in str(self.settings.get("tg_lockouts", "")).split(",") if x.strip().isdigit()]
        if self.tg_request(TG_CLEAR) is None:
            return
        for tg in tgs:
            self.tg_request(TG_LOCK, tg)
        if tgs:
            self.say(audio=f"{len(tgs)} talk group(s) locked out on the radio")

    def tg_command(self, op, tg):
        st = self.tg_request(op, tg)
        if st is None:
            self.say(audio="talk group lockout / hold needs firmware r15-trunk-dev25 or later")
            return
        held, _, locked = st
        self.say(tg_state=(held, locked))
        if self.log:
            self.log.write(f"TG op {op} {tg}: held {held}, locked out {locked}")

    SCAN_OPTS = ("scan_dwell_ms", "scan_priority", "scan_resume", "scan_hold_s", "scan_delay_ms")

    def scan_opts(self, values):
        """dev25 console: the radio's own scan settings (radio op SETTING; saved by the radio): values written first
        when given, then read back from the view"""
        for k, v in (values or {}).items():
            self.dl.setting(k, int(v))
        v = self.dl.view()
        self.say(scan_opts={k: int(v.get("set." + k, 0) or 0) for k in self.SCAN_OPTS if "set." + k in v})

    def apx_permit(self, on=None):
        """dev70: the radio's "APX-style permit" setting, written first when given, then read back. None: the
        firmware has no such setting"""
        if on is not None:
            self.dl.setting(SET_APX_PERMIT, int(on))
        v = self.dl.view(["audio"]).get("set.apx_permit")
        self.apx = None if v is None else str(v) == "1"
        self.say(apx=self.apx)

    # --- dual watch: the marked channel and the one the radio is on ---

    def dual(self, what):
        d = self.dl
        v = d.view(["core", "channel", "features"])
        on = str(v.get("scan")) == "dual"
        here = (int(v.get("zone_index") or 0), int(v.get("zone_pos") or 0), str(v.get("channel_name") or ""))
        vfo, trunked = str(v.get("vfo")) != "0", str(v.get("ch.kind", "0")) in ("1", "3")
        full = str(v.get("dual.built")) == "1"      # dev53: two zones, A/B
        if on and what == "swap" and not full:
            self.say(audio="dual watch: A/B needs firmware dev53")
            return
        if on and what == "swap":
            b = str(v.get("dual.sel")) != "b"
            d.scan("select", 1 if b else 0)
            self.say(audio=f"dual watch: {'B' if b else 'A'} selected")
            return
        if on and what == "toggle":
            d.scan("stop")
            self.say(audio="dual watch off")
            return
        m = self.dual_mark
        why = ("stop it before marking another channel" if on else
               "it is off" if what == "swap" else
               "pick a programmed channel, not the VFO" if vfo else
               "trunked channels can't be watched: the radio would lose their control channel" if trunked else None)
        if why is None and what == "mark":
            self.dual_mark = here
            self.say(audio=f"dual watch: {here[2]} marked. Go to the other channel and press Dual on/off")
            return
        if why is None:
            why = ("mark a channel first (Mark for dual), then go to the other one" if m is None else
                   f"{m[2]} is the marked one: go to the other channel" if m[:2] == here[:2] else
                   "stop the scan first" if str(v.get("scan")) != "off" else
                   "channels from two zones need firmware dev53" if m[0] != here[0] and not full else None)
        if why:
            self.say(audio=f"dual watch: {why}")
            return
        if m[0] == here[0]:
            d.scan("dual", m[1])
        else:                               # two zones: dev53 takes both channels
            d.radio(self.rd.OP_SCAN, struct.pack("<BHHHH", 3, m[1], m[0], here[1], here[0]))
        time.sleep(0.6)
        v = d.view(["features"])
        started = str(v.get("scan")) == "dual"
        if started and {str(v.get("dual.a")), str(v.get("dual.b"))} == {f"{z}:{p}" for z, p, _ in (m, here)}:
            self.say(audio=f"dual watch: {here[2]} (A) and {m[2]} (B)")
            return
        if started:
            d.scan("stop")                  # not the two channels asked for
        self.say(audio="dual watch did not start")

    def command(self, what, arg=None):
        d = self.dl
        if what == "dual":
            try:
                self.dual(arg)
            except self.rd.DebugLinkError as e:
                self.say(audio=f"dual watch: {e}")
            return
        if what == "radio_scan":
            try:
                d.scan("toggle")
            except self.rd.DebugLinkError as e:
                self.say(audio=f"scan: {e}")
            return
        if what in ("zone_step", "zone_home"):
            v = d.view(["core"])
            n = int(v.get("zone_count") or 0)
            if n:
                z = 0 if what == "zone_home" else (int(v.get("zone_index") or 0) + int(arg)) % n
                d.zone(z)
            return
        if what == "tg":
            self.tg_command(*arg)
            return
        if what == "scan_opts":
            try:
                self.scan_opts(arg)
            except Exception as e:
                self.say(audio=f"scan options: {e}")
            return
        if what == "apx_permit":
            try:
                self.apx_permit(arg)
            except Exception as e:          # noqa: BLE001
                self.say(audio=f"talk permit setting: {e}", apx=self.apx)
            return
        if what == "p2raw_arm":
            try:
                d.request(0x61, bytes([4]))
                self.p2raw = {"t": 0.0, "state": None}
            except self.rd.DebugLinkError:
                self.say(p2="raw capture: this firmware has none (needs r15-trunk-dev24)")
            return
        if what == "scan":
            lo, hi, step, dwell, hold = arg
            d.vfo(True)
            d.dmr_fields(mode="p25")
            d.p25_settings_update(rx_nac=0xF7E, rx_tgid=0)
            self.scan = {"lo": lo, "hi": hi, "step": step, "dwell": dwell, "hold": hold, "hz": lo, "pass": 1,
                         "t": 0.0, "base": None, "holding": False, "quiet": 0.0}
            self.tune(lo)
        elif what == "stop_scan":
            if self.scan:
                self.say(scan_state=f"stopped at {self.scan['hz'] / 1e6:.4f} MHz (the VFO stays there)")
            self.scan = None
        elif what == "tune":
            self.scan = None
            d.vfo(True)
            d.dmr_fields(mode="p25")
            d.p25_settings_update(rx_nac=0xF7E, rx_tgid=0)
            d.vfo_set(arg)
            self.say(scan_state=f"listening on {arg / 1e6:.4f} MHz, any NAC, any talk group")
        elif what == "channel":
            self.scan = None
            d.vfo(False)
            self.say(scan_state="back on the channel")

    def p25_now(self):
        v = self.dl.view(["core", "p25"])
        return {"rssi": v.get("rssi_dbm"), "units": int(v.get("p25.units") or 0), "voice": int(v.get("p25.voice") or 0),
                "rx": v.get("p25.rx") == "1", "nac": int(v.get("p25.nac") or 0), "tg": int(v.get("p25.dst") or 0),
                "src": int(v.get("p25.src") or 0), "enc": v.get("p25.enc") == "1", "unit": v.get("p25.unit") == "1"}

    def tune(self, hz):
        s = self.scan
        s["hz"] = hz
        self.dl.vfo_set(hz)
        s["base"] = self.p25_now()
        s["t"] = time.monotonic() + s["dwell"]
        s["holding"] = False
        self.say(scan_pos=(hz, s["pass"]))

    def scan_step(self, now):
        s = self.scan
        if now < s["t"]:
            time.sleep(0.02)
            return
        cur = self.p25_now()
        b = s["base"]
        units, voice = cur["units"] - b["units"], cur["voice"] - b["voice"]
        if units > 0 or voice > 0:
            self.say(scan_hit={"hz": s["hz"], "units": units, "voice": voice, **cur})
        talking = cur["rx"] or voice > 0
        if s["hold"] and talking:
            # A call: stay while it goes on (counted from the last frame heard), so the speaker plays it
            s["holding"] = True
            s["quiet"] = now
            s["base"] = cur
            s["t"] = now + 0.5
            return
        if s["holding"] and now - s["quiet"] < 3.0:
            s["base"] = cur
            s["t"] = now + 0.5
            return
        nxt = s["hz"] + s["step"]
        if nxt > s["hi"]:
            nxt = s["lo"]
            s["pass"] += 1
        self.tune(nxt)

    def read_audio(self, expect):
        _, r = self.dl.request(CMD_SPK_TAP, bytes([TAP_READ]))
        written, dropped, n = struct.unpack_from("<IIB", r)
        o = 9
        for _ in range(n):
            seq, pred, idx = struct.unpack_from("<IhB", r, o)
            p2_live = self.p2 is not None and time.monotonic() - self.p2.voice_at < 0.5
            if expect is not None and seq != expect:
                lost = (seq - expect) & 0xFFFFFFFF
                if lost < 50 and not p2_live:   # a short gap: keep the timing with silence
                    self.out(self.np.zeros(160 * lost, dtype=self.np.int16))
            if not p2_live:                 # the PC's Phase 2 speech plays instead of the radio's
                self.out(self.np.array(ima_decode(pred, idx, r[o + 7:o + 87]), dtype=self.np.int16))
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

BG, FG, DIM, BAD = "#1d1f21", "#e6e6e6", "#9a9a9a", "#e57373"
CABLE_WORDS = ("prolific", "ch340", "ch341", "ftdi", "cp210", "usb serial", "usb-serial", "usb-to-serial", "pl2303")


def list_ports():
    """[(device, description, is a USB serial cable)], cables first"""
    try:
        from serial.tools import list_ports as lp
        found = [(p.device, p.description or p.device) for p in lp.comports()]
    except Exception:
        found = []
    rows = [(d, desc, any(w in desc.lower() for w in CABLE_WORDS)) for d, desc in found]
    num = lambda d: int("".join(c for c in d if c.isdigit()) or 0)
    return sorted(rows, key=lambda r: (not r[2], num(r[0])))


def probe(rd, port):
    """The radio's version text on a port, or None. Only cable ports are probed: a Bluetooth port can hang or
    start a pairing"""
    try:
        dl = rd.DebugLink(port, timeout=0.6)
    except Exception:
        return None
    try:
        v = dl.version() if hasattr(dl, "version") else None
        return v if v else "radio"
    except Exception:
        return None
    finally:
        try:
            dl.s.close()
        except Exception:
            pass


def fm_status(rec_on, fm_calls, rec_fm):
    """What happens to FM calls, in one line for the console window and the settings"""
    if not fm_calls:
        return "FM calls: not logged or recorded"
    if not (rec_on and rec_fm):
        return "FM calls: logged only, FM recording OFF"
    return "FM calls: logged, recorded when FM audio reaches the PC"


def work_area(win):
    """The desktop's free width and height (the screen less the taskbar), in Tk's pixels"""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):     # SPI_GETWORKAREA
            return r.right - r.left, r.bottom - r.top
    except (AttributeError, OSError):
        pass
    return win.winfo_screenwidth(), win.winfo_screenheight() - 60


class ScrollBody:
    """A window's panels in a frame that scrolls: the window never grows taller than the desktop, and a scroll bar
    shows only while something is out of sight"""

    def __init__(self, win):
        from tkinter import ttk
        self.win = win
        self.canvas = tk.Canvas(win, bg=BG, highlightthickness=0, bd=0, yscrollincrement=20)
        self.bar = ttk.Scrollbar(win, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.frame = tk.Frame(self.canvas, bg=BG)
        self.canvas.create_window(0, 0, window=self.frame, anchor="nw")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        win.grid_rowconfigure(0, weight=1)
        win.grid_columnconfigure(0, weight=1)
        self.frame.bind("<Configure>", lambda e: self.fit())
        self.canvas.bind("<Configure>", lambda e: self.show_bar())
        win.bind("<MouseWheel>", self.wheel, add="+")

    def room(self):
        """The most height the panels get: the desktop's, less the title bar, the menu and the frame"""
        return work_area(self.win)[1] - int(70 * self.win.winfo_fpixels("1i") / 96)

    def fit(self):
        w, h = self.frame.winfo_reqwidth(), self.frame.winfo_reqheight()
        self.canvas.configure(scrollregion=(0, 0, w, h), width=w, height=min(h, self.room()))
        self.show_bar()
        self.win.after_idle(self.on_screen)

    def show_bar(self):
        if self.frame.winfo_reqheight() > self.canvas.winfo_height() + 1:
            self.bar.grid(row=0, column=1, sticky="ns")
        else:
            self.bar.grid_remove()
            self.canvas.yview_moveto(0)

    def on_screen(self):
        """A window grown past the taskbar moves up (a panel shown, a bigger zoom)"""
        try:
            if not self.win.winfo_ismapped():
                return
            over = self.win.winfo_rooty() + self.win.winfo_height() + 8 - work_area(self.win)[1]
            if over > 0 and self.win.winfo_y() > 0:
                self.win.geometry(f"+{self.win.winfo_x()}+{max(0, self.win.winfo_y() - over)}")
        except tk.TclError:
            pass

    def wheel(self, e):
        try:
            if not self.bar.winfo_ismapped() or e.widget.winfo_class() in (
                    "Treeview", "Listbox", "Text", "Scale", "TScale", "TCombobox", "TSpinbox"):
                return
        except (AttributeError, tk.TclError):
            return
        self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")


class Console:
    """One window per radio. All windows share the process; a port is used by one window at a time"""

    open_ports = set()

    def __init__(self, app, rd, port=None, no_audio=False, scale=0):
        self.settings = app.settings
        self.app, self.rd, self.no_audio = app, rd, no_audio
        self.scale_arg = scale
        self.scale = self.fit_scale()
        self.link = None
        self.player = None
        self.photo = None
        self.frames, self.status = queue.Queue(), queue.Queue()
        self.win = tk.Toplevel(app.root)
        self.win.configure(bg=BG)
        self.win.title("DM-32 console")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.build_menu()
        self.body = ScrollBody(self.win).frame

        top = tk.Frame(self.body, bg=BG)
        top.grid(row=0, column=0, columnspan=2, sticky="we", padx=12, pady=(10, 0))
        tk.Label(top, text="Port", fg=FG, bg=BG).pack(side="left")
        self.port_var = tk.StringVar()
        self.port_menu = tk.OptionMenu(top, self.port_var, "")
        self.port_menu.configure(width=34)
        self.port_menu.pack(side="left", padx=6)
        tk.Button(top, text="Refresh", command=self.refresh_ports).pack(side="left")
        tk.Button(top, text="Find radios", command=self.find).pack(side="left", padx=4)
        self.conn_btn = tk.Button(top, text="Connect", width=10, command=self.toggle)
        self.conn_btn.pack(side="left", padx=4)
        tk.Button(top, text="New window", command=lambda: app.new_console()).pack(side="left", padx=4)

        self.screen = tk.Label(self.body, bg="black", bd=0)
        self.screen.grid(row=1, column=0, rowspan=3, padx=12, pady=12)
        self.info = tk.Label(self.body, text="", fg=FG, bg=BG, justify="left", anchor="w", font=("Consolas", 10))
        self.info.grid(row=4, column=0, sticky="we", padx=12)
        self.linkl = tk.Label(self.body, text="pick a port and Connect", fg=DIM, bg=BG, anchor="w", justify="left",
                              wraplength=560, font=("Segoe UI", 9))
        self.linkl.grid(row=5, column=0, columnspan=2, sticky="we", padx=12, pady=(0, 8))

        pad = tk.Frame(self.body, bg=BG)
        self.pad = pad
        pad.grid(row=1, column=1, padx=(0, 12), pady=12, sticky="n")
        for r, row in enumerate(KEYPAD):
            for c, (label, name) in enumerate(row):
                b = tk.Button(pad, text=label, width=7, command=lambda n=name: self.send(n))
                b.grid(row=r, column=c, padx=2, pady=2)
                b.bind("<Button-3>", lambda e, n=name: self.send(n, rd.LONG))
        tk.Button(pad, text="Monitor", width=24, command=lambda: self.send("monitor")).grid(
            row=6, column=0, columnspan=3, pady=(6, 2))
        tk.Label(pad, text="right click: long press", fg=DIM, bg=BG, font=("Segoe UI", 8)).grid(
            row=7, column=0, columnspan=3)
        # Quick actions: the side keys as the radio has them set (Settings > Keys, or the editor's Side keys tab),
        # and the actions used most while listening
        qa = tk.LabelFrame(pad, text="Quick actions", fg=FG, bg=BG, padx=4, pady=4)
        qa.grid(row=8, column=0, columnspan=3, pady=(8, 0), sticky="we")
        quick = [("SK1", lambda: self.send("user1")), ("SK1 long", lambda: self.send("user1", rd.LONG)),
                 ("SK2", lambda: self.send("user2")), ("SK2 long", lambda: self.send("user2", rd.LONG)),
                 ("Scan on/off", lambda: self.quick("radio_scan")),
                 ("Lock out TG", lambda: self.tg_op(TG_LOCK, 0)), ("Hold TG", lambda: self.tg_op(TG_HOLD, 0)),
                 ("Release hold", lambda: self.tg_op(TG_RELEASE, 0)), ("Prev zone", lambda: self.quick("zone_step", -1)),
                 ("Next zone", lambda: self.quick("zone_step", 1)), ("Home zone", lambda: self.quick("zone_home")),
                 ("Name talker…", lambda: self.name_unit()), ("Mark for dual", lambda: self.quick("dual", "mark")),
                 ("Dual on/off", lambda: self.quick("dual", "toggle")), ("Dual A/B", lambda: self.quick("dual", "swap"))]
        for i, (label, cmd) in enumerate(quick):
            tk.Button(qa, text=label, width=10, command=cmd).grid(row=i // 3, column=i % 3, padx=1, pady=1)

        audio = tk.Frame(self.body, bg=BG)
        audio.grid(row=2, column=1, padx=(0, 12), sticky="n")
        tk.Label(audio, text="PC volume", fg=FG, bg=BG).grid(row=0, column=0, sticky="w")
        self.vol = tk.Scale(audio, from_=0, to=400, orient="horizontal", length=200, showvalue=False, bg=BG,
                            fg=FG, highlightthickness=0)
        self.vol.set(100)
        self.vol.grid(row=1, column=0)
        self.muted = tk.BooleanVar(value=False)
        tk.Checkbutton(audio, text="Mute", variable=self.muted, fg=FG, bg=BG, selectcolor="#333",
                       activebackground=BG).grid(row=2, column=0, sticky="w")
        self.meter = tk.Canvas(audio, width=200, height=8, bg="#333", highlightthickness=0)
        self.meter.grid(row=3, column=0, pady=4)
        self.bar = self.meter.create_rectangle(0, 0, 0, 8, fill="#4caf50", width=0)
        self.audiol = tk.Label(audio, text="", fg=DIM, bg=BG, wraplength=200, justify="left",
                               font=("Segoe UI", 8))
        self.audiol.grid(row=4, column=0, sticky="w")
        recf = tk.Frame(audio, bg=BG)
        recf.grid(row=5, column=0, sticky="w", pady=(4, 0))
        self.recl = tk.Label(recf, text="", fg=DIM, bg=BG, font=("Segoe UI", 9, "bold"), anchor="w")
        self.recl.pack(anchor="w")
        self.fml = tk.Label(recf, text="", fg=DIM, bg=BG, font=("Segoe UI", 9), anchor="w")
        self.fml.pack(anchor="w")
        self.p2l = tk.Label(audio, text="", fg=DIM, bg=BG, wraplength=200, justify="left", font=("Segoe UI", 8))
        self.p2l.grid(row=6, column=0, sticky="w")
        # The radio's own setting (Settings > Sound > APX-style permit): off until ticked
        self.apx_var = tk.BooleanVar(value=False)
        self.apx_chk = tk.Checkbutton(audio, text="APX-style talk permit tone", variable=self.apx_var, fg=FG, bg=BG,
                                      selectcolor="#333", activebackground=BG, takefocus=0, state="disabled",
                                      command=self.set_apx)
        self.apx_chk.grid(row=7, column=0, sticky="w")

        self.build_history()
        self.build_scan()
        self.apply_settings()
        self.win.bind("<Key>", self.on_key)
        self.refresh_ports(prefer=port)
        if port:
            self.connect()
        self.poll()

    # --- menu, settings, calls ---

    def fit_scale(self):
        want = self.scale_arg or self.settings["scale"]
        if want:
            return want
        # Fit the display: the radio's 220x310 screen plus about 330 px of controls below it
        h = self.app.root.winfo_screenheight()
        return 2 if h >= 310 * 2 + 360 else 1.5 if h >= 310 * 1.5 + 330 else 1

    def build_menu(self):
        st = self.settings
        bar = tk.Menu(self.win)
        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="Settings...", command=lambda: SettingsDialog(self.app))
        m.add_command(label="Install or update firmware...", command=lambda: self.app.firmware_wizard(self))
        m.add_separator()
        m.add_command(label="Open recordings folder", command=lambda: open_path(self.settings.rec_dir()))
        m.add_command(label="Open logs folder", command=lambda: open_path(home() / "logs"))
        m.add_separator()
        m.add_command(label="New window", command=lambda: self.app.new_console())
        m.add_command(label="Close window", command=self.close)
        bar.add_cascade(label="Console", menu=m)
        self.view_vars = {k: tk.BooleanVar(value=st[k]) for k in ("keypad", "history", "on_top")}
        self.rec_var = tk.BooleanVar(value=st["rec_on"])
        self.p2_var = tk.BooleanVar(value=st["p2_on"])
        self.rec_live = False
        v = tk.Menu(bar, tearoff=0)
        v.add_checkbutton(label="Keypad", variable=self.view_vars["keypad"], command=lambda: self.flip("keypad"))
        v.add_checkbutton(label="Call history", variable=self.view_vars["history"],
                          command=lambda: self.flip("history"))
        v.add_checkbutton(label="Always on top", variable=self.view_vars["on_top"],
                          command=lambda: self.flip("on_top"))
        v.add_command(label="Show / hide P25 scan", command=lambda: self.toggle_scan())
        bar.add_cascade(label="View", menu=v)
        r = tk.Menu(bar, tearoff=0)
        r.add_checkbutton(label="Record calls", variable=self.rec_var,
                          command=lambda: self.flip("rec_on", self.rec_var))
        self.fm_vars = {k: tk.BooleanVar(value=st[k]) for k in ("fm_calls", "rec_fm")}
        r.add_checkbutton(label="Log FM calls", variable=self.fm_vars["fm_calls"],
                          command=lambda: self.flip("fm_calls", self.fm_vars["fm_calls"]))
        r.add_checkbutton(label="Record FM calls (needs Record calls and Log FM calls)",
                          variable=self.fm_vars["rec_fm"], command=lambda: self.flip("rec_fm", self.fm_vars["rec_fm"]))
        r.add_command(label="Recordings: play, name, export...", command=self.recordings_window)
        r.add_command(label="Recording options...", command=lambda: SettingsDialog(self.app, "Recording"))
        r.add_command(label="Open recordings folder", command=lambda: open_path(self.settings.rec_dir()))
        bar.add_cascade(label="Record", menu=r)
        rm = tk.Menu(bar, tearoff=0)
        rm.add_command(label="Scan options (on the radio)...", command=self.scan_options)
        rm.add_command(label="Locked-out talk groups...", command=self.lockout_list)
        rm.add_command(label="Scan activity...", command=self.scan_activity)
        bar.add_cascade(label="Radio", menu=rm)
        p = tk.Menu(bar, tearoff=0)
        p.add_checkbutton(label="Decode Phase 2 on the PC", variable=self.p2_var,
                          command=lambda: self.flip("p2_on", self.p2_var))
        p.add_command(label="Phase 2 options...", command=lambda: SettingsDialog(self.app, "Phase 2"))
        p.add_separator()
        p.add_command(label="Capture raw Phase 2 signal (next call)", command=self.p2raw_arm)
        self.p2auto_var = tk.BooleanVar(value=st.get("p2raw_auto", False))
        p.add_checkbutton(label="Keep capturing every Phase 2 call", variable=self.p2auto_var,
                          command=self.p2raw_auto)
        bar.add_cascade(label="Phase 2", menu=p)
        c = tk.Menu(bar, tearoff=0)
        c.add_command(label="Codeplug editor...", command=lambda: self.app.codeplug(self))
        c.add_command(label="Read from radio...", command=lambda: self.app.codeplug(self, read=True))
        c.add_separator()
        c.add_command(label="Add the selected call's talk group...", command=self.add_call_tg)
        bar.add_cascade(label="Codeplug", menu=c)
        h = tk.Menu(bar, tearoff=0)
        h.add_command(label="Help contents", accelerator="F1", command=self.show_help)
        h.add_command(label="About", command=self.about)
        bar.add_cascade(label="Help", menu=h)
        self.win.bind("<F1>", lambda e: self.show_help())
        self.win.configure(menu=bar)

    def show_help(self, section=""):
        """Help > Help contents (F1): docs/help/index.html in the web browser (tools/help_open.py)"""
        try:
            import help_open
            if help_open.open_help(home(), section):
                return
        except Exception as e:              # noqa: BLE001
            log_error("help", type(e), e, e.__traceback__)
        messagebox.showinfo("Help", "The help page is not in this copy of the console: see docs/help/HELP.md in "
                            "the source.", parent=self.win)

    def about(self):
        messagebox.showinfo("About", "Open25 console for the Baofeng DM-32UV\n\nThe radio's screen, keys "
                            "and audio on the PC, call history, recording, the codeplug editor and the firmware "
                            "wizard.\n\nNoncommercial use only (PolyForm Noncommercial 1.0.0); the parts it builds on keep their own licences, see LICENSE and CREDITS.md.\n\nHelp: F1",
                            parent=self.win)

    def scan_options(self):
        if not self.link:
            self.playl.configure(text="connect to the radio first", fg=DIM)
            return
        self.scan_dlg = ScanOptions(self)
        self.link.keys.put(("cmd", "scan_opts", None))

    def scan_activity(self):
        """The channels the radio's scan stopped on for calls (most recent first), how often, for how
        long, and the stops it leaves out as birdies (a steady carrier with nothing to stop for, three sweeps running:
        out for 5 minutes). Read from the radio every 10 s"""
        win = tk.Toplevel(self.win)
        win.title("Scan activity")
        head = tk.Label(win, justify="left", anchor="w")
        head.pack(fill="x", padx=8, pady=6)
        cols = ("Channel", "Name", "Calls", "Time on calls", "Last heard")
        tv = ttk.Treeview(win, columns=cols, show="headings", height=16)
        for c, w in zip(cols, (70, 170, 60, 100, 110)):
            tv.heading(c, text=c)
            tv.column(c, width=w, anchor="w")
        tv.pack(fill="both", expand=True, padx=8)

        def ago(sec):
            return f"{sec} s ago" if sec < 120 else f"{sec // 60} min ago" if sec < 7200 else f"{sec // 3600} h ago"

        def fill():
            if not win.winfo_exists():
                return
            a = getattr(self, "scan_act", None)
            tv.delete(*tv.get_children())
            if a is None:
                head.configure(text="Nothing from the radio yet (needs dev53 firmware and a connected radio; read "
                                    "every 10 s).")
            else:
                late = int(time.time() - a["at"])
                for ch, name, hits, held, sec in a["rows"]:
                    tv.insert("", "end", values=("VFO" if ch == 0 else ch, name, hits,
                                                 f"{held // 60} min {held % 60} s" if held >= 60 else f"{held} s",
                                                 ago(sec + late)))
                head.configure(text=f"Calls the scan stopped on since the radio started (most recent first). "
                                    f"Birdies left out now: {a['birdies']} ({a['birdie_total']} since power on): a "
                                    "channel with a steady carrier and nothing to stop for, three sweeps running, "
                                    "is skipped for 5 minutes.")
            win.after(5000, fill)
        fill()
        tk.Button(win, text="Close", command=win.destroy).pack(side="right", padx=8, pady=8)

    def lockout_list(self):
        tgs = self.tg_locked()
        win = tk.Toplevel(self.win)
        win.title("Locked-out talk groups")
        tk.Label(win, text="Never followed on any trunked channel (kept here, sent to the radio when it connects)",
                 justify="left").pack(anchor="w", padx=8, pady=6)
        lb = tk.Listbox(win, height=12, width=48, selectmode="extended")
        for tg in tgs:
            lb.insert("end", f"{tg}  {tg_name(tg)}")
        lb.pack(fill="both", expand=True, padx=8)

        def unlock():
            for i in reversed(lb.curselection()):
                self.tg_lockout(tgs[i], False)
                lb.delete(i)
                del tgs[i]
        tk.Button(win, text="Let the selected back in", command=unlock).pack(side="left", padx=8, pady=8)
        tk.Button(win, text="Close", command=win.destroy).pack(side="right", padx=8, pady=8)

    def p2raw_auto(self):
        self.settings["p2raw_auto"] = bool(self.p2auto_var.get())
        self.settings.save()
        if self.settings["p2raw_auto"]:
            self.p2raw_arm()

    def p2raw_arm(self):
        """dev24: the radio keeps the first 1.5 s of raw samples of the next Phase 2 call; saved in recordings/p2raw"""
        if self.link:
            self.link.keys.put(("cmd", "p2raw_arm"))
            self.p2l.configure(text="Phase 2: raw capture armed: waiting for a Phase 2 call")
        else:
            self.p2l.configure(text="Phase 2: connect to the radio first")

    def flip(self, key, var=None):
        var = var or self.view_vars[key]
        self.settings[key] = bool(var.get())
        self.settings.save()
        self.app.apply_settings()

    def apply_settings(self):
        st = self.settings
        for k, var in self.view_vars.items():
            var.set(st[k])
        self.rec_var.set(st["rec_on"])
        for k, var in self.fm_vars.items():
            var.set(st[k])
        self.p2_var.set(st["p2_on"])
        if st["keypad"]:
            self.pad.grid()
        else:
            self.pad.grid_remove()
        if st["history"]:
            self.hist_box.grid()
        else:
            self.hist_box.grid_remove()
        self.win.attributes("-topmost", bool(st["on_top"]))
        self.scale = self.fit_scale()
        self.move_audio()
        self.show_rec()
        if not st["p2_on"]:
            self.p2l.configure(text="")

    def show_rec(self):
        st = self.settings
        fm_off = st["fm_calls"] and not (st["rec_on"] and st["rec_fm"])
        self.fml.configure(text=fm_status(st["rec_on"], st["fm_calls"], st["rec_fm"]),
                           fg="#ffb74d" if fm_off else DIM)
        if not st["rec_on"]:
            self.recl.configure(text="Recording off", fg=DIM)
            return
        parts = []
        for m, lst, what in ((st["rec_mode"], st["rec_tgs"], "TG"), (st["rec_ch_mode"], st["rec_chs"], "ch")):
            if m == "only":
                parts.append(f"only {what} {lst}")
            elif m == "except":
                parts.append(f"not {what} {lst}")
        mode = (" or " if st["rec_join"] == "either" else ", ").join(parts) or "all calls"
        if self.rec_live:
            self.recl.configure(text=f"REC  ({mode})", fg="#e57373")
        else:
            self.recl.configure(text=f"Recording {mode}", fg="#ffb74d")

    def build_history(self):
        from tkinter import ttk
        box = tk.LabelFrame(self.body, text=" Calls ", fg=FG, bg=BG)
        self.hist_box = box
        box.grid(row=1, column=2, rowspan=4, sticky="ns", padx=(0, 12), pady=12)
        self.nowl = tk.Label(box, text="", fg="#81c784", bg=BG, anchor="w", justify="left", wraplength=400,
                             font=("Segoe UI", 9, "bold"))
        self.nowl.pack(fill="x", padx=4, pady=(2, 4))
        cols = ("time", "tg", "name", "ch", "from", "secs", "rec")
        self.hist = ttk.Treeview(box, columns=cols, show="headings", height=16)
        for c, label, w in zip(cols, ("Time", "TG", "Name", "Channel", "From", "Sec", "Rec"), (62, 52, 120, 90, 110, 36, 34)):
            self.hist.heading(c, text=label)
            self.hist.column(c, width=w, anchor="w" if c in ("name", "ch", "from") else "center", stretch=c == "name")
        self.hist.pack(fill="both", expand=True, padx=4)
        self.hist.bind("<Double-1>", lambda e: self.play_selected())
        self.hist.bind("<Button-3>", self.hist_menu)
        self.hist_files = {}
        btns = tk.Frame(box, bg=BG)
        btns.pack(fill="x", padx=4, pady=4)
        self.play_btn = tk.Button(btns, text="Play", width=7, command=self.play_selected)
        self.play_btn.pack(side="left", padx=2)
        tk.Button(btns, text="Name…", width=7, command=self.name_selected).pack(side="left", padx=2)
        tk.Button(btns, text="Recordings…", width=11, command=self.recordings_window).pack(side="left", padx=2)
        tk.Button(btns, text="Clear", width=7, command=self.clear_history).pack(side="left", padx=2)
        self.play_name = None
        self.play_prog = tk.Canvas(box, height=6, bg="#333", highlightthickness=0)
        self.play_prog.pack(fill="x", padx=6, pady=(0, 2))
        self.play_bar = self.play_prog.create_rectangle(0, 0, 0, 6, fill="#81c784", width=0)
        self.playl = tk.Label(box, text="", fg=FG, bg=BG, anchor="w", font=("Segoe UI", 9))
        self.playl.pack(fill="x", padx=4, pady=(0, 4))

    def clear_history(self):
        self.hist_files.clear()
        for i in self.hist.get_children():
            self.hist.delete(i)

    def ensure_player(self):
        """The audio output, opened if it isn't yet; False (and why, on the audio line) when it can't be"""
        if self.player is not None:
            return True
        try:
            import numpy as np
            import sounddevice as sd
            self.player = Player(sd, np, int(self.settings["audio_buffer_ms"]),
                                 audio_device(sd, self.settings["audio_device"]))
            return True
        except Exception as e:              # noqa: BLE001
            self.audiol.configure(text=f"no audio on this PC: {e}")
            return False

    def set_apx(self):
        if self.link:
            self.link.keys.put(("cmd", "apx_permit", bool(self.apx_var.get())))

    def show_apx(self, on, linked=True):
        """The radio's setting: True, False, or None when it has none"""
        self.apx_var.set(bool(on))
        self.apx_chk.configure(state="disabled" if on is None else "normal", text="APX-style talk permit tone" +
                               (" (needs dev70)" if on is None and linked else ""))

    def move_audio(self):
        """Put the sound on the speakers the settings name"""
        if self.player is None:
            return
        try:
            import sounddevice as sd
            dev = audio_device(sd, self.settings["audio_device"])
            if dev != self.player.device or not self.player.stream:
                self.player.move(sd, dev)
        except Exception as e:              # noqa: BLE001
            self.audiol.configure(text=f"can't play on those speakers: {e}")

    def play_selected(self):
        sel = self.hist.selection()
        f = self.hist_files.get(sel[0]) if sel else None
        if not f:
            if sel:
                self.playl.configure(text="that call was not recorded", fg=DIM)
            return
        self.play_file(f)

    def play_file(self, f):
        try:
            import numpy as np
            pcm = load_wav(f, np)
        except Exception as e:              # noqa: BLE001
            self.playl.configure(text=f"can't play {Path(f).name}: {e}", fg=BAD)
            return
        if not self.ensure_player():
            self.playl.configure(text="no audio output to play on", fg=BAD)
            return
        self.player.play_clip(pcm)
        self.play_name = Path(f).stem
        self.play_btn.configure(text="Stop", command=self.stop_play)

    def recordings_window(self):
        w = getattr(self, "rec_win", None)
        if w is not None and w.win.winfo_exists():
            w.reload()
            w.win.deiconify()
            w.win.lift()
            return

        def load(path):
            import numpy as np
            return load_wav(path, np)
        self.rec_win = recordings.Window(self, load)

    def name_selected(self):
        sel = self.hist.selection()
        f = self.hist_files.get(sel[0]) if sel else None
        if not f:
            self.playl.configure(text="select a recorded call first", fg=DIM)
            return
        rows = recordings.read_index(self.settings.rec_dir())[0]
        old = next((r.get("title") or "" for r in rows if r.get("file") and recordings.same_file(r["file"], f)), "")
        self.name_recording(f, old, self.win)

    def name_recording(self, f, old, parent):
        """Ask for a recording's name and give it: the file, calls.csv and every window's call list. True: done"""
        title = recordings.ask_title(parent, f, old)
        if title is None:
            return False
        try:
            new = recordings.set_title(self.settings.rec_dir(), f, title)
        except OSError as e:
            messagebox.showerror("Name this recording", f"Not renamed: {e}\n\nIs the recording open in another "
                                 "program, or calls.csv open in Excel?", parent=parent)
            return False
        for c in self.app.consoles:
            for iid, p in c.hist_files.items():
                if recordings.same_file(p, f):
                    c.hist_files[iid] = str(new)
        self.playl.configure(text=f"recording is now {new.name}", fg=DIM)
        return True

    def stop_play(self):
        if self.player:
            self.player.stop_clip()

    def show_play(self):
        st = self.player.clip_state() if self.player else None
        if st is None:
            if self.play_name is not None:
                self.play_name = None
                self.playl.configure(text="", fg=FG)
                self.play_btn.configure(text="Play", command=self.play_selected)
            return
        pos, n = st
        self.playl.configure(text=f"\u25b6 {self.play_name}  {pos:4.1f} / {n:.1f} s", fg="#81c784")
        self.play_prog.coords(self.play_bar, 0, 0, int(self.play_prog.winfo_width() * pos / max(n, 0.1)), 6)

    def hist_menu(self, e):
        iid = self.hist.identify_row(e.y)
        if not iid:
            return
        self.hist.selection_set(iid)
        tg = self.hist.set(iid, "tg")
        m = tk.Menu(self.win, tearoff=0)
        m.add_command(label="Play", command=self.play_selected)
        if iid in self.hist_files:
            m.add_command(label="Name this recording…", command=self.name_selected)
        frm = self.hist.set(iid, "from").split()
        if frm and frm[0].isdigit():
            m.add_command(label=f"Name unit {frm[0]}…", command=lambda: self.name_unit(int(frm[0])))
        if tg:
            m.add_command(label=f"Add talk group {tg} to the codeplug...", command=self.add_call_tg)
            m.add_separator()
            locked = int(tg) in self.tg_locked()
            m.add_command(label=f"Let talk group {tg} back in" if locked else f"Lock out talk group {tg}",
                          command=lambda: self.tg_lockout(int(tg), not locked))
            m.add_command(label=f"Hold on talk group {tg}", command=lambda: self.tg_op(TG_HOLD, int(tg)))
            m.add_command(label="Release the hold", command=lambda: self.tg_op(TG_RELEASE, 0))
            m.add_separator()
            m.add_command(label=f"Always record talk group {tg}", command=lambda: self.rec_rule("tg", tg, True))
            m.add_command(label=f"Never record talk group {tg}", command=lambda: self.rec_rule("tg", tg, False))
        ch = self.hist.set(iid, "ch")
        if ch:
            m.add_command(label=f"Record only on channel {ch}", command=lambda: self.rec_rule("ch", ch, True))
            m.add_command(label=f"Never record on channel {ch}", command=lambda: self.rec_rule("ch", ch, False))
        m.tk_popup(e.x_root, e.y_root)

    def name_unit(self, uid=None):
        """A unit ID's name (data/radio_ids.csv): from a call's row, or (no uid) the last call's talker"""
        if uid is None:
            for iid in self.hist.get_children():
                frm = self.hist.set(iid, "from").split()
                if frm and frm[0].isdigit():
                    uid = int(frm[0])
                    break
        if uid is None:
            self.playl.configure(text="no call with a unit ID yet", fg=DIM)
            return
        from tkinter import simpledialog
        name = simpledialog.askstring("Name unit", f"Name for unit {uid} (empty: forget it)",
                                      initialvalue=unit_name(uid), parent=self.win)
        if name is None:
            return
        save_unit_name(uid, name)
        for iid in self.hist.get_children():          # the calls already listed show it too
            frm = self.hist.set(iid, "from").split()
            if frm and frm[0] == str(uid):
                self.hist.set(iid, "from", f"{uid} {name.strip()}".strip())
        self.playl.configure(text=f"unit {uid} saved as {name.strip() or '(no name)'}", fg=DIM)

    def rec_rule(self, what, item, record):
        """Right click: a talk group or channel into the recording rules. Recording it: on an "only" rule it joins the
        list, on an "except" rule it leaves it, on "all" the rule becomes "only" it. Not recording it: the reverse"""
        mk, lk = ("rec_mode", "rec_tgs") if what == "tg" else ("rec_ch_mode", "rec_chs")
        st = self.settings
        items = [x.strip() for x in st[lk].split(",") if x.strip()]
        same = [x for x in items if x.lower() == str(item).lower()]
        others = [x for x in items if x.lower() != str(item).lower()]
        mode = st[mk]
        if record:
            if mode == "except":
                items = others
            elif mode == "only":
                items = items if same else items + [str(item)]
            else:
                mode, items = "only", [str(item)]
        else:
            if mode == "only":
                items = others
                if not items:
                    mode = "all"
            elif mode == "except":
                items = items if same else items + [str(item)]
            else:
                mode, items = "except", [str(item)]
        st[mk], st[lk] = mode, ", ".join(items)
        if not st["rec_on"] and record:
            st["rec_on"] = True
        st.save()
        self.app.apply_settings()

    # dev25: talk group lockout and hold (the radio keeps them; the lockouts are also saved here and sent on connect)
    def quick(self, what, arg=None):
        """A Quick actions button: the command for the link thread"""
        if self.link is None:
            return
        self.link.keys.put(("cmd", what, arg))

    def tg_locked(self):
        return [int(x) for x in str(self.settings.get("tg_lockouts", "")).split(",") if x.strip().isdigit()]

    def tg_lockout(self, tg, on):
        tgs = [x for x in self.tg_locked() if x != tg] + ([tg] if on else [])
        self.settings["tg_lockouts"] = ",".join(str(x) for x in tgs)
        self.settings.save()
        self.tg_op(TG_LOCK if on else TG_UNLOCK, tg)
        self.playl.configure(text=f"talk group {tg} " + ("locked out" if on else "back in"), fg=DIM)

    def tg_op(self, op, tg):
        if not self.link:
            self.playl.configure(text="connect to the radio first", fg=DIM)
            return
        self.link.keys.put(("cmd", "tg", (op, tg)))

    def add_call_tg(self):
        sel = self.hist.selection()
        if not sel or not self.hist.set(sel[0], "tg"):
            self.playl.configure(text="select a call with a talk group first", fg=DIM)
            return
        name = self.hist.set(sel[0], "name")
        for k in ("P2 ", "DMR "):
            if name.startswith(k):
                name = name[len(k):]
        self.app.codeplug_add(self, int(self.hist.set(sel[0], "tg")), name)

    def history_add(self, row):
        who = (str(row["src"]) + (" " + row["who"] if row["who"] else "")) if row["src"] else ""
        name = row["name"].split(" [")[0] if row["name"] else ""
        if row["kind"] in ("P2", "DMR"):
            name = row["kind"] + " " + name
        elif row["kind"] == "FM":
            name = "FM" + (f"  {row['rssi']} dBm" if row.get("rssi") not in (None, "") else "")
        iid = self.hist.insert("", 0, values=(row["time"][11:], row["tg"] or "", name, row.get("channel", ""), who,
                                             f"{row['secs']:.0f}", "yes" if row["file"] else "enc" if row.get("enc") else
                                             "no audio" if row.get("silent") else "log"))
        if row["file"]:
            self.hist_files[iid] = row["file"]
        for old in self.hist.get_children()[500:]:
            self.hist_files.pop(old, None)
            self.hist.delete(old)

    # --- P25 scan ---

    def toggle_scan(self):
        self.scan_shown = not self.scan_shown
        if self.scan_shown:
            self.scan_box.grid(row=7, column=0, columnspan=2, sticky="we", padx=12, pady=(0, 10))
            self.scan_btn.configure(text="Hide P25 scan")
        else:
            self.scan_box.grid_remove()
            self.scan_btn.configure(text="Show P25 scan")

    def build_scan(self):
        from tkinter import ttk
        box = tk.LabelFrame(self.body, text=" P25 scan ", fg=FG, bg=BG)
        self.scan_box = box
        self.scan_shown = False
        self.scan_btn = tk.Button(self.body, text="Show P25 scan", command=self.toggle_scan)
        self.scan_btn.grid(row=6, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 10))
        self.scan_vars = {}
        for i, (key, label, default, w) in enumerate((("lo", "From MHz", "165.0000", 9), ("hi", "To MHz", "167.6000", 9),
                                                      ("step", "Step kHz", "12.5", 5), ("dwell", "Dwell ms", "400", 5))):
            tk.Label(box, text=label, fg=FG, bg=BG).grid(row=0, column=2 * i, sticky="e", padx=(6, 2))
            v = tk.StringVar(value=default)
            tk.Entry(box, textvariable=v, width=w).grid(row=0, column=2 * i + 1, sticky="w")
            self.scan_vars[key] = v
        self.hold = tk.BooleanVar(value=True)
        tk.Checkbutton(box, text="Stop on calls", variable=self.hold, fg=FG, bg=BG, selectcolor="#333",
                       activebackground=BG).grid(row=0, column=8, padx=6)
        btns = tk.Frame(box, bg=BG)
        btns.grid(row=1, column=0, columnspan=9, sticky="w", pady=4, padx=4)
        tk.Button(btns, text="Scan", width=9, command=self.scan_start).pack(side="left", padx=2)
        tk.Button(btns, text="Stop", width=9, command=lambda: self.cmd("stop_scan")).pack(side="left", padx=2)
        tk.Button(btns, text="Listen here", width=11, command=self.scan_listen).pack(side="left", padx=2)
        tk.Button(btns, text="Back to channel", width=14, command=lambda: self.cmd("channel")).pack(side="left", padx=2)
        tk.Button(btns, text="Clear list", width=9, command=self.scan_clear).pack(side="left", padx=2)
        self.scan_state = tk.Label(box, text="sweeps the band in P25 mode with any NAC and any talk group; "
                                   "double click a row to listen there", fg=DIM, bg=BG, anchor="w")
        self.scan_state.grid(row=2, column=0, columnspan=9, sticky="we", padx=4)
        cols = ("freq", "hits", "calls", "tg", "src", "nac", "enc", "rssi", "last")
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=7)
        for c, label, w in zip(cols, ("MHz", "P25 seen", "voice", "last TG", "from", "NAC", "encrypted", "RSSI",
                                      "last heard"), (80, 65, 55, 65, 75, 50, 70, 50, 75)):
            self.tree.heading(c, text=label)
            self.tree.column(c, width=w, anchor="center")
        self.tree.grid(row=3, column=0, columnspan=9, sticky="we", padx=4, pady=(2, 6))
        self.tree.bind("<Double-1>", lambda e: self.scan_listen())
        self.hits = {}

    def cmd(self, what, arg=None):
        if not self.link:
            self.scan_state.configure(text="connect to a radio first", fg=BAD)
            return
        self.link.keys.put(("cmd", what, arg))

    def scan_start(self):
        try:
            v = {k: float(x.get()) for k, x in self.scan_vars.items()}
            lo, hi = int(round(v["lo"] * 1e6)), int(round(v["hi"] * 1e6))
            step, dwell = int(round(v["step"] * 1e3)), v["dwell"] / 1000.0
            if not (lo < hi and 2500 <= step <= 1000000 and 0.1 <= dwell <= 10):
                raise ValueError
        except ValueError:
            self.scan_state.configure(text="check the range: From below To, step 2.5 kHz or more, dwell 100 ms or more",
                                      fg=BAD)
            return
        n = (hi - lo) // step + 1
        self.scan_state.configure(text=f"scanning {n} frequencies, about {n * (dwell + 0.25):.0f} s a pass", fg=FG)
        self.cmd("scan", (lo, hi, step, dwell, self.hold.get()))

    def scan_listen(self):
        sel = self.tree.selection()
        if not sel:
            self.scan_state.configure(text="pick a row in the list first", fg=BAD)
            return
        self.cmd("tune", int(sel[0]))

    def scan_clear(self):
        self.hits.clear()
        for i in self.tree.get_children():
            self.tree.delete(i)

    def scan_show(self, kv):
        if "scan_pos" in kv:
            hz, n = kv["scan_pos"]
            self.scan_state.configure(text=f"pass {n}: {hz / 1e6:.4f} MHz", fg=FG)
        if "scan_state" in kv:
            self.scan_state.configure(text=kv["scan_state"], fg=FG)
        if "scan_hit" in kv:
            h = kv["scan_hit"]
            hz = h["hz"]
            row = self.hits.setdefault(hz, {"hits": 0, "calls": 0, "tg": "", "src": "", "enc": ""})
            row["hits"] += 1
            if h["voice"] > 0 or h["rx"]:
                row["calls"] += 1
                if h["tg"]:
                    row["tg"] = ("unit " if h["unit"] else "") + str(h["tg"])
                if h["src"]:
                    row["src"] = str(h["src"])
                row["enc"] = "yes" if h["enc"] else "no"
            vals = (f"{hz / 1e6:.4f}", row["hits"], row["calls"], row["tg"], row["src"], f"{h['nac']:03X}",
                    row["enc"], h["rssi"], time.strftime("%H:%M:%S"))
            if self.tree.exists(str(hz)):
                self.tree.item(str(hz), values=vals)
            else:
                self.tree.insert("", "end", iid=str(hz), values=vals)
            if h["voice"] > 0 or h["rx"]:
                self.scan_state.configure(text=f"call on {hz / 1e6:.4f} MHz: TG {row['tg'] or '?'} from "
                                          f"{row['src'] or '?'}" + (" (encrypted: no audio)" if h["enc"] else ""),
                                          fg=FG)

    # --- ports ---

    def refresh_ports(self, prefer=None):
        self.ports = list_ports()
        menu = self.port_menu["menu"]
        menu.delete(0, "end")
        labels = {}
        for dev, desc, cable in self.ports:
            busy = " (open in another window)" if dev in Console.open_ports and dev != self.port() else ""
            label = f"{dev}: {desc}{busy}"
            labels[dev] = label
            menu.add_command(label=label, command=lambda l=label: self.port_var.set(l))
        cur = prefer or self.port()
        if cur not in labels:
            cur = next((d for d, _, cable in self.ports if cable and d not in Console.open_ports), None)
            cur = cur or next((d for d, _, _ in self.ports if d not in Console.open_ports), None)
        self.port_var.set(labels.get(cur, cur or ""))
        if not self.ports:
            self.linkl.configure(text="no COM ports found: plug in the programming cable, then Refresh", fg=BAD)

    def port(self):
        v = self.port_var.get() if hasattr(self, "port_var") else ""
        return v.split(":", 1)[0].strip() or None

    def find(self):
        """Ask each free cable port whether a radio answers"""
        if self.link:
            self.linkl.configure(text="Disconnect first to search", fg=DIM)
            return
        cables = [d for d, _, cable in self.ports if cable and d not in Console.open_ports]
        if not cables:
            self.linkl.configure(text="no free USB serial cable ports to search (Bluetooth ports are skipped)", fg=BAD)
            return
        self.linkl.configure(text="searching " + ", ".join(cables) + " ...", fg=DIM)

        def work():
            hits = [p for p in cables if probe(self.rd, p)]
            self.status.put({"found": hits, "searched": cables})
        threading.Thread(target=work, daemon=True).start()

    # --- link ---

    def toggle(self):
        if self.link:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        port = self.port()
        if not port:
            self.linkl.configure(text="pick a port first", fg=BAD)
            return
        if port in Console.open_ports:
            self.linkl.configure(text=f"{port} is already open in another console window", fg=BAD)
            return
        if not self.no_audio and self.ensure_player():
            self.audiol.configure(text="waiting for the radio")
        Console.open_ports.add(port)
        self.link = Link(self.rd, port, self.player, self.frames, self.status, self.settings)
        self.link.start()
        self.conn_btn.configure(text="Disconnect")
        self.port_menu.configure(state="disabled")
        self.win.title(f"DM-32 console - {port}")
        self.linkl.configure(text=f"connecting to {port} ...", fg=DIM)

    def disconnect(self):
        if not self.link:
            return
        link, self.link = self.link, None
        link.stop.set()
        link.join(timeout=3)
        Console.open_ports.discard(link.port)
        self.conn_btn.configure(text="Connect")
        self.port_menu.configure(state="normal")
        self.show_apx(None, linked=False)
        self.win.title("DM-32 console")
        self.linkl.configure(text=f"disconnected from {link.port}", fg=DIM)

    def send(self, name, gesture=None):
        if self.link:
            self.link.keys.put((name, self.rd.PRESS if gesture is None else gesture))

    def on_key(self, e):
        if isinstance(e.widget, tk.Entry):
            return
        name = KEYBOARD.get(e.keysym) or KEYBOARD.get(e.char)
        if name:
            self.send(name)

    # --- drawing ---

    def poll(self):
        if not self.win.winfo_exists():
            return
        try:
            while True:
                w, h, rgb = self.frames.get_nowait()
                photo = tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + rgb, format="PPM")
                if self.scale == 1.5:
                    photo = photo.zoom(3).subsample(2)
                elif self.scale > 1:
                    photo = photo.zoom(int(self.scale))
                self.photo = photo
                self.screen.configure(image=photo, width=photo.width(), height=photo.height())
        except queue.Empty:
            pass
        try:
            while True:
                self.show(self.status.get_nowait())
        except queue.Empty:
            pass
        if self.player:
            self.player.gain = self.vol.get() / 100.0
            self.player.muted = self.muted.get()
            self.meter.coords(self.bar, 0, 0, int(200 * min(1.0, self.player.level)), 8)
        self.show_play()
        self.win.after(50, self.poll)

    def show(self, kv):
        if "link" in kv and (self.link or not kv.get("ok", True)):
            self.linkl.configure(text=kv["link"], fg=FG if kv.get("ok") else BAD)
        if "audio" in kv:
            self.audiol.configure(text=kv["audio"])
        if "logfile" in kv:
            self.audiol.configure(text=self.audiol.cget("text") + "   log: " + kv["logfile"])
        if "call_start" in kv:
            c = kv["call_start"]
            who = f"  from {c['src']} {unit_name(c['src'])}" if c["src"] else ""
            self.nowl.configure(text=f"FM {c['ch']}" if c["kind"] == "FM" else f"{c['kind'] + ' ' if c['kind'] in ('P2', 'DMR') else ''}TG {c['tg']} {c['name']}{who}")
        if "call_end" in kv:
            self.nowl.configure(text="")
            self.history_add(kv["call_end"])
        if "recording" in kv:
            self.rec_live = kv["recording"]
            self.show_rec()
        if "rec" in kv:
            self.recl.configure(text=kv["rec"], fg=BAD)
        if "p2" in kv:
            self.p2l.configure(text="Phase 2: " + kv["p2"])
        if "apx" in kv:
            self.show_apx(kv["apx"])
        if "scan_opts" in kv and getattr(self, "scan_dlg", None) is not None:
            self.scan_dlg.fill(kv["scan_opts"])
        if "tg_state" in kv:
            held, locked = kv["tg_state"]
            self.audiol.configure(text=(f"holding TG {held}" if held else "no talk group held") +
                                  (f"; locked out: {', '.join(str(x) for x in locked)}" if locked else ""))
        self.scan_show(kv)
        if "found" in kv:
            hits = kv["found"]
            if hits:
                self.refresh_ports(prefer=hits[0])
                self.linkl.configure(text="radio found on " + ", ".join(hits) + ": press Connect", fg=FG)
            else:
                self.linkl.configure(text="no radio answered on " + ", ".join(kv["searched"]) +
                                     " (is it on, with Open25 firmware, and the port not open elsewhere?)", fg=BAD)
        if "scan_act" in kv:
            self.scan_act = kv["scan_act"]
        if "probe" in kv:
            self.playl.configure(text=f"The radio has found {kv['probe']} DMR trunked channel(s): Codeplug > Trunked "
                                      "systems > Add found channels saves them", fg=FG)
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
                    src = v.get("p25.src") if str(v.get("p25.src", "0")) != "0" else v.get("p25t.src", "?")
                    lines.append(f"TG {tg} {tg_name(tg, v.get('p25t.cc_hz'))}  from {src} {unit_name(src)}")
                lines.append(f"site {v.get('p25t.rfss')}-{v.get('p25t.site')}  grants {v.get('p25t.grants')} "
                             f"(TDMA {v.get('p25t.tdma')})  followed {v.get('p25t.follows')}  "
                             f"voice frames {v.get('p25v.frames', '?')}")
                if v.get("p25t.scans") is not None:
                    lines.append(f"site scan: {v.get('p25t.scans')} moves, {v.get('p25t.heard')} sites heard")
                if str(v.get("p25t.refused_tg", "0")) != "0":
                    lines.append(f"last refused TG {v.get('p25t.refused_tg')} "
                                 f"{tg_name(v.get('p25t.refused_tg'), v.get('p25t.cc_hz'))}: "
                                 f"{REFUSE.get(str(v.get('p25t.refused')), v.get('p25t.refused'))}")
            self.info.configure(text="\n".join(lines))

    def close(self):
        self.disconnect()
        if self.player:
            self.player.close()
        self.win.destroy()
        self.app.closed(self)


def load_wav(path, np):
    """A WAV file as int16 mono at RATE (other rates resampled, stereo mixed down)"""
    import wave
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        raise ValueError(f"{width * 8}-bit audio: only 16-bit is played here")
    pcm = np.frombuffer(raw, dtype="<i2")
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if rate != RATE and len(pcm):
        x = np.arange(0, len(pcm), rate / RATE)
        pcm = np.interp(x, np.arange(len(pcm)), pcm)
    return np.asarray(pcm).astype(np.int16)


def log_error(where, exc_type, exc, tb):
    """An error nothing caught, into logs/console-errors.txt (the exe has no console to print it on)"""
    import traceback
    try:
        f = home() / "logs" / "console-errors.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as out:
            out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n")
            out.write("".join(traceback.format_exception(exc_type, exc, tb)))
    except Exception:                       # noqa: BLE001
        pass


def open_path(path):
    """A file or folder in its Windows program (Explorer, the media player)"""
    import os
    import subprocess
    path = Path(path)
    if not path.suffix:
        path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(path))            # noqa: S606
    else:
        subprocess.Popen(["xdg-open", str(path)])


def audio_device(sd, name):
    """The output device of this name (Settings > Audio), None for the system's default"""
    if not name:
        return None
    try:
        for i, d in enumerate(sd.query_devices()):
            if d["name"] == name and d["max_output_channels"] > 0:
                return i
    except Exception:                          # noqa: BLE001
        pass
    return None


def output_devices():
    try:
        import sounddevice as sd
        seen, out = set(), []
        for d in sd.query_devices():
            if d["max_output_channels"] > 0 and d["name"] not in seen:
                seen.add(d["name"])
                out.append(d["name"])
        return out
    except Exception:                          # noqa: BLE001
        return []


class SettingsDialog:
    """Console > Settings: one window, tabs for recording, audio, interface and Phase 2"""

    open = None

    def __init__(self, app, tab=None):
        from tkinter import ttk, filedialog
        if SettingsDialog.open and SettingsDialog.open.win.winfo_exists():
            SettingsDialog.open.win.lift()
            return
        SettingsDialog.open = self
        self.app, st = app, app.settings
        self.filedialog = filedialog
        self.win = tk.Toplevel(app.root)
        self.win.title("Console settings")
        self.win.resizable(False, False)
        nb = ttk.Notebook(self.win)
        nb.pack(fill="both", expand=True, padx=10, pady=10)
        self.nb = nb
        self.v = {}

        def page(title):
            f = ttk.Frame(nb, padding=10)
            nb.add(f, text=title)
            return f

        def row(f, r, label, widget, note=""):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3, padx=(0, 8))
            widget.grid(row=r, column=1, sticky="w", pady=3)
            if note:
                ttk.Label(f, text=note, foreground="#777").grid(row=r, column=2, sticky="w", padx=8)

        def var(key, kind=tk.StringVar):
            self.v[key] = kind(value=st[key])
            return self.v[key]

        f = page("Recording")
        row(f, 0, "Record calls", ttk.Checkbutton(f, variable=var("rec_on", tk.BooleanVar)),
            "each call to its own WAV, with calls.csv as the index")
        dirf = ttk.Frame(f)
        ttk.Entry(dirf, textvariable=var("rec_dir"), width=36).pack(side="left")
        ttk.Button(dirf, text="Browse", command=self.browse_dir).pack(side="left", padx=4)
        row(f, 1, "Folder", dirf, f"empty: {home() / 'recordings'}")
        mode = ttk.Combobox(f, values=["all", "only", "except"], state="readonly", width=10, textvariable=var("rec_mode"))
        row(f, 2, "Talk group rule", mode, "all; only the talk groups below; all except them")
        row(f, 3, "Talk groups", ttk.Entry(f, textvariable=var("rec_tgs"), width=36), "e.g. 30584, 30580-30589")
        chm = ttk.Combobox(f, values=["all", "only", "except"], state="readonly", width=10,
                           textvariable=var("rec_ch_mode"))
        row(f, 4, "Channel rule", chm, "all; only on the channels below; all except them")
        row(f, 5, "Channels", ttk.Entry(f, textvariable=var("rec_chs"), width=36),
            "names or numbers, e.g. MMR ALL, CFA MAIN, 74")
        join = ttk.Combobox(f, values=["both", "either"], state="readonly", width=10, textvariable=var("rec_join"))
        row(f, 6, "Record when", join, "both rules allow it; or either one does")
        row(f, 7, "Shortest kept (s)", ttk.Spinbox(f, from_=0, to=30, increment=0.5, width=6,
                                                   textvariable=var("rec_min_s", tk.DoubleVar)))
        row(f, 8, "Call ends after (s)", ttk.Spinbox(f, from_=0.5, to=15, increment=0.5, width=6,
                                                     textvariable=var("rec_tail_s", tk.DoubleVar)),
            "of silence: replies within it stay in the same file")
        row(f, 9, "File names", ttk.Entry(f, textvariable=var("rec_name"), width=36),
            "from {" + "} {".join(recordings.TOKENS) + "}")
        row(f, 10, "Log calls without audio", ttk.Checkbutton(f, variable=var("log_calls", tk.BooleanVar)),
            "every call gets a line in calls.csv, recorded or not")
        row(f, 11, "Log FM calls", ttk.Checkbutton(f, variable=var("fm_calls", tk.BooleanVar)),
            "squelch openings on FM channels: channel, length and signal")
        fm_box = ttk.Checkbutton(f, variable=var("rec_fm", tk.BooleanVar))
        row(f, 12, "Record FM calls", fm_box, "needs Record calls and Log FM calls")
        fm_note = ttk.Label(f, text="", font=("Segoe UI", 9, "bold"), anchor="w")
        fm_note.grid(row=13, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(f, text="The radio plays FM on its own speaker path, which the cable does not carry: an FM call keeps "
                          "a WAV only\nwhen sound reached the PC. Calls with no sound are logged (Rec: \"no audio\") "
                          "and keep no file.", foreground="#777", justify="left").grid(
            row=14, column=0, columnspan=3, sticky="w")

        def fm_state(*_):
            rec, log, fm = (bool(self.v[k].get()) for k in ("rec_on", "fm_calls", "rec_fm"))
            fm_box.configure(state="normal" if rec and log else "disabled")
            fm_note.configure(text=fm_status(rec, log, fm), foreground="#b26a00" if log and not (rec and fm) else "#555")
        for k in ("rec_on", "fm_calls", "rec_fm"):
            self.v[k].trace_add("write", fm_state)
        fm_state()

        f = page("Audio")
        devs = ["(system default)"] + output_devices()
        dv = var("audio_device")
        if not dv.get():
            dv.set(devs[0])
        row(f, 0, "Output", ttk.Combobox(f, values=devs, state="readonly", width=40, textvariable=dv))
        row(f, 1, "Buffer (ms)", ttk.Spinbox(f, from_=60, to=1000, increment=20, width=6,
                                             textvariable=var("audio_buffer_ms", tk.IntVar)),
            "more: fewer dropouts, more delay")
        ttk.Label(f, text="Output and buffer apply at the next Connect.", foreground="#777").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        f = page("Interface")
        sc = tk.StringVar(value={0: "auto", 1: "1", 1.5: "1.5", 2: "2"}.get(st["scale"], "auto"))
        self.v["scale"] = sc
        row(f, 0, "Screen zoom", ttk.Combobox(f, values=["auto", "1", "1.5", "2"], state="readonly", width=8,
                                              textvariable=sc), "auto: what fits the display")
        row(f, 1, "Screen refresh", ttk.Combobox(f, values=["normal", "slow", "off"], state="readonly", width=8,
                                                 textvariable=var("screen")),
            "slow / off leave the cable to audio and Phase 2")
        row(f, 2, "Keypad", ttk.Checkbutton(f, variable=var("keypad", tk.BooleanVar)))
        row(f, 3, "Call history", ttk.Checkbutton(f, variable=var("history", tk.BooleanVar)))
        row(f, 4, "Always on top", ttk.Checkbutton(f, variable=var("on_top", tk.BooleanVar)))

        f = page("Phase 2")
        row(f, 0, "Decode Phase 2 on the PC", ttk.Checkbutton(f, variable=var("p2_on", tk.BooleanVar)))
        row(f, 1, "Both time slots", ttk.Checkbutton(f, variable=var("p2_both", tk.BooleanVar)),
            "off: only the slot the radio was granted")
        libf = ttk.Frame(f)
        ttk.Entry(libf, textvariable=var("p2_mbe"), width=36).pack(side="left")
        ttk.Button(libf, text="Browse", command=self.browse_lib).pack(side="left", padx=4)
        row(f, 2, "Voice library", libf, "empty: p2mbe.dll beside the decoder")
        ttk.Label(f, text="The radio receives the two-slot (TDMA) voice channel and sends its slots over the cable; the "
                          "PC decodes and plays them.\nNeeds the Phase 2 firmware build; encrypted calls are skipped.",
                  foreground="#777", justify="left").grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))

        if tab:
            for i in range(nb.index("end")):
                if nb.tab(i, "text") == tab:
                    nb.select(i)
        b = ttk.Frame(self.win)
        b.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(b, text="Save", command=self.save).pack(side="right")
        ttk.Button(b, text="Cancel", command=self.win.destroy).pack(side="right", padx=6)

    def browse_dir(self):
        d = self.filedialog.askdirectory(parent=self.win, initialdir=str(self.app.settings.rec_dir()))
        if d:
            self.v["rec_dir"].set(d)

    def browse_lib(self):
        f = self.filedialog.askopenfilename(parent=self.win, filetypes=[("library", "*.dll *.so"), ("all", "*.*")])
        if f:
            self.v["p2_mbe"].set(f)

    def save(self):
        st = self.app.settings
        for k, var in self.v.items():
            try:
                val = var.get()
            except (tk.TclError, ValueError):
                continue
            d = SETTINGS[k]
            if k == "scale":
                val = {"auto": 0, "1": 1, "1.5": 1.5, "2": 2}.get(val, 0)
            elif k == "audio_device" and val == "(system default)":
                val = ""
            elif isinstance(d, bool):
                val = bool(val)
            elif isinstance(d, float):
                val = float(val)
            elif isinstance(d, int):
                val = int(val)
            st[k] = val
        st.save()
        self.app.apply_settings()
        self.win.destroy()


class App:
    def __init__(self, rd, args):
        self.rd, self.args = rd, args
        self.root = tk.Tk()
        try:                            # the window icon (the exe has it; from source it is in images/)
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent / "images"))
            self.root.iconbitmap(default=str(base / "open25.ico"))
        except tk.TclError:
            pass
        self.root.withdraw()            # every console is a Toplevel; the hidden root keeps Tk alive
        self.root.report_callback_exception = lambda t, e, tb: log_error("window", t, e, tb)
        sys.excepthook = lambda t, e, tb: log_error("main", t, e, tb)
        threading.excepthook = lambda a: log_error(f"thread {a.thread.name if a.thread else ''}", a.exc_type,
                                                   a.exc_value, a.exc_traceback)
        try:
            import faulthandler             # a hard crash (in the audio or serial driver) leaves its stack here
            (home() / "logs").mkdir(parents=True, exist_ok=True)
            self._fault = open(home() / "logs" / "console-crash.txt", "a", encoding="utf-8")
            faulthandler.enable(self._fault)
        except Exception:                   # noqa: BLE001
            pass
        self.settings = Settings()
        self.consoles = []

    def apply_settings(self):
        for c in self.consoles:
            c.apply_settings()

    def new_console(self, port=None):
        self.consoles.append(Console(self, self.rd, port, self.args.no_audio, self.args.scale))

    def closed(self, c):
        self.consoles.remove(c)
        if not self.consoles:
            self.root.destroy()

    # --- codeplug ---

    def editor(self, console):
        """The codeplug editor window (made, or brought up); None when the editor can't load"""
        ed = getattr(self, "_editor", None)
        if ed is not None and ed.winfo_exists():
            ed.deiconify()
            ed.lift()
            if console.port() and console.port() != ed.port_name():
                ed.port.set(console.port())     # the cable moved (a new COM number): follow the console
            return ed
        try:
            import codeplug_editor
        except Exception as e:              # noqa: BLE001
            console.playl.configure(text=f"codeplug editor not available: {e}", fg=BAD)
            return None
        self._released = []
        ed = codeplug_editor.Editor(self.root, None, console.port(), (self._release, self._retake))
        ed.on_open = lambda: self._pending_add(ed)
        self._editor = ed
        return ed

    def firmware_wizard(self, console):
        """dev25: install (from stock) or update the firmware, step by step (tools/flash_wizard.py)"""
        try:
            import flash_wizard
        except Exception as e:              # noqa: BLE001
            console.playl.configure(text=f"firmware wizard not available: {e}", fg=BAD)
            return

        def before(port):
            held = [c for c in self.consoles if c.link and c.link.port == port]
            for c in held:
                c.disconnect()
                c.linkl.configure(text=f"{port}: the firmware wizard has it", fg=DIM)
            self._wiz_released = held
            return True

        def after(port):
            held, self._wiz_released = getattr(self, "_wiz_released", []), []
            for c in held:
                if c.win.winfo_exists() and not c.link:
                    self.root.after(8000, c.connect)    # the radio restarts after a flash
        flash_wizard.Wizard(self.root, console.port(), str(home()), (before, after))

    def codeplug(self, console, read=False):
        ed = self.editor(console)
        if ed is not None and read:
            ed.read_radio()

    def _release(self, port):
        """Before the editor reads or writes the radio: every console window on that port lets go of it"""
        held = [c for c in self.consoles if c.link and c.link.port == port]
        if not held and getattr(self, "_editor", None) is not None:
            # the editor still names an old COM port (the cable was replugged): use the one the console has
            live = [c for c in self.consoles if c.link]
            if len(live) == 1:
                port = live[0].link.port
                self._editor.port.set(port)
                held = live
        if held and not messagebox.askokcancel(
                "Codeplug", f"The console lets go of {port} while the radio is read or written, then connects again.",
                parent=getattr(self, "_editor", None)):
            return False
        for c in held:
            c.disconnect()
            c.linkl.configure(text=f"{port}: the codeplug editor has it", fg=DIM)
        self._released = held
        return True

    def _retake(self, port):
        """After the transfer: the windows that let go connect again (the radio may be restarting: the link retries)"""
        held, self._released = self._released, []
        for c in held:
            if c.win.winfo_exists() and not c.link:
                self.root.after(1500, c.connect)

    def codeplug_add(self, console, tg, name):
        """A talk group from the Calls panel into the codeplug open in the editor (read from the radio first when none
        is open)"""
        ed = self.editor(console)
        if ed is None:
            return
        self._pending = (tg, name)
        if ed.cp is None:
            if messagebox.askyesno("Codeplug", f"To add talk group {tg}, the editor needs the radio's codeplug.\n\n"
                                               "Read it from the radio now?", parent=ed):
                ed.read_radio()
            return
        self._pending_add(ed)

    def _pending_add(self, ed):
        pend, self._pending = getattr(self, "_pending", None), None
        if not pend or ed.cp is None:
            return
        tg, name = pend
        try:
            i = ed.add_talkgroup(tg, name[:16] or f"TG {tg}")
        except Exception as e:              # noqa: BLE001
            messagebox.showerror("Codeplug", str(e), parent=ed)
            return
        ed.changed()
        msg = f"Talk group {tg} is contact {i} ({ed.cp.contacts()[i][0]})."
        if messagebox.askyesno("Codeplug", msg + "\n\nPut it in an RX group list too, so a channel hears it?",
                               parent=ed):
            try:
                n = ed.pick_list("RX group list", f"Talk group {tg} goes into the list.")
                if n is not None:
                    ed.add_to_list(n, [i])
                    msg += f" In list {ed.cp.rx_lists()[n][0]}."
            except Exception as e:          # noqa: BLE001
                messagebox.showerror("RX group list", str(e), parent=ed)
            ed.changed()
        ed.nb.select(2)
        if ed.tg_tree.exists(str(i)):
            ed.tg_tree.selection_set(str(i))
            ed.tg_tree.see(str(i))
        ed.status.set(msg + " Write to radio to send it.")


def selftest(a):
    lines = [f"Open25 console self test {time.strftime('%Y-%m-%d %H:%M:%S')}, frozen={FROZEN}, home={home()}"]

    def check(label, fn):
        try:
            lines.append(f"ok    {label}: {fn()}")
        except Exception as e:             # noqa: BLE001
            lines.append(f"FAIL  {label}: {e!r}")

    check("debug link", lambda: find_debuglink(a.rfoundry_tools).__file__)
    check("screenshot codec", lambda: find_debuglink(a.rfoundry_tools).stubtool_module().__file__)
    check("ports", lambda: ", ".join(d for d, _, _ in list_ports()) or "none")
    check("audio outputs", lambda: len(output_devices()))
    check("talk group names", lambda: f"{sum(len(v) for v in TgNames().tgs.values())} talk groups")
    check("settings", lambda: Settings().path)
    check("recordings", lambda: f"{len(recordings.listing(Settings().rec_dir()))} found")

    def editor():
        import codeplug_editor
        cc = codeplug_editor.find_cps_client()
        if cc is None:
            raise RuntimeError("cps_client not found")
        return f"{codeplug_editor.__file__}, cps_client {cc.__file__}"
    check("codeplug editor", editor)

    def p2():
        m = load_p2()
        if isinstance(m, str):
            raise RuntimeError(m)
        v = m.Voice(False, None, Settings()["p2_mbe"] or None)
        return f"{m.__file__}, vocoder {len(v._voc(0).frame(bytes(9))[0])} samples a frame"
    check("Phase 2 decoder", p2)

    def wizard():
        import flash_wizard as W
        mods = [W.load_mod("serial_loader"), W.load_mod("hrc7000_codec"), W.load_mod("cps_client"), W.rfoundry_cli()]
        return ", ".join(m.__name__ for m in mods) + f"; dm32 loader model {mods[0].MODELS['dm32'].name}"
    check("firmware wizard", wizard)

    def rr():
        import rr_client
        return f"{rr_client.ENDPOINT} (HTTPS only), application key {'built in' if rr_client.builtin_key() else 'asked for'}"
    check("RadioReference download", rr)
    out = home() / "logs" / "selftest.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", action="append",
                    help="connect to this port at start (auto: the first programming cable found); give it again for more "
                         "radios, each in its own window")
    ap.add_argument("--scale", type=float, default=0, help="screen zoom (1, 1.5, 2); default: what fits the display")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--rfoundry-tools")
    ap.add_argument("--selftest", action="store_true",
                    help="check the parts load (debug link, audio, Phase 2 decoder and voice) into logs/selftest.txt")
    a = ap.parse_args()
    if a.selftest:
        selftest(a)
        return
    rd = find_debuglink(a.rfoundry_tools)
    app = App(rd, a)
    for p in a.port or [None]:
        if p and p.lower() == "auto":       # the cable's COM number changes with the USB socket
            p = next((d for d, _, cable in list_ports() if cable), None)
        app.new_console(p)
    app.root.mainloop()


if __name__ == "__main__":
    main()

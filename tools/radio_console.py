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
from fractions import Fraction
import argparse
import collections
import os
import queue
import struct
import sys
import threading
import time
import tkinter as tk

from audio_recording import CallRecorder

ROOT = Path(__file__).resolve().parents[1]

CMD_SPK_TAP = 0x25
CMD_P25_MOT = 0x27     # Motorola grants switch (r15-trunk-dev13+): op 0 status, 1 on, 2 off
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

    def __init__(self, sd, np, prefill_ms=160):
        self.np = np
        self.buf = collections.deque()
        self.lock = threading.Lock()
        self.prefill = RATE * prefill_ms // 1000
        self.queued = 0
        self.playing = False
        self.gain = 1.0
        self.muted = False
        self.level = 0.0
        self.discarded = 0
        self.runs_dry = 0
        self.output_underflows = 0
        self.stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=160, callback=self._cb)
        self.stream.start()

    def push(self, samples):
        with self.lock:
            self.buf.append(samples)
            self.queued += len(samples)
            if self.queued > RATE:             # more than a second behind: drop the oldest
                while self.queued > self.prefill and self.buf:
                    discarded = len(self.buf.popleft())
                    self.queued -= discarded
                    self.discarded += discarded

    def _cb(self, out, frames, t, status):
        np = self.np
        need = frames
        parts = []
        with self.lock:
            if getattr(status, "output_underflow", False):
                self.output_underflows += 1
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
                self.runs_dry += 1
        pcm = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
        if len(pcm) < frames:
            pcm = np.concatenate([pcm, np.zeros(frames - len(pcm), dtype=np.int16)])
        if len(pcm):
            self.level = float(np.abs(pcm).max()) / 32768.0
        g = 0.0 if self.muted else self.gain
        out[:, 0] = np.clip(pcm.astype(np.float32) * g, -32768, 32767).astype(np.int16)

    def stats(self):
        with self.lock:
            return {"pc_queue_ms": self.queued * 1000 // RATE,
                    "pc_discarded_samples": self.discarded, "pc_buffer_runs_dry": self.runs_dry,
                    "pc_output_underflows": self.output_underflows}

    def close(self):
        self.stream.stop()
        self.stream.close()


REFUSE = {"1": "encrypted", "2": "TDMA (Phase 2)", "3": "no channel plan yet"}
TRUNK_EVENTS = ("p25t.state", "p25t.cc_hz", "p25t.site", "p25t.hunts", "p25t.cc_lost", "p25t.grants",
                "p25t.follows", "p25t.tg", "p25t.voice_hz", "p25t.refused_tg", "p25t.no_iden", "p25t.voice_lost",
                "p25t.wrong_sys", "p25.voice", "p25v.frames", "p25t.scans", "p25t.heard")


def fit_screen_zoom(width, height, available_width, available_height):
    steps = max(1, min(8, int(min(available_width / width, available_height / height) * 4)))
    zoom = Fraction(steps, 4)
    return zoom.numerator, zoom.denominator


def listening_profiles(codeplug):
    import cpmodel as model
    channels = {channel.n: channel for channel in codeplug.channels()}
    zones = codeplug.zones()
    contacts = codeplug.contacts()
    profiles = []
    for index, (_, zone_name, members) in enumerate(zones):
        active = [number for number in members if number in channels]
        for position, number in enumerate(active):
            channel = channels[number]
            system = codeplug.systems.get(channel.system)
            tag = channel.live_tag()
            if (channel.kind != model.KIND_P25_TRUNK or not channel.rx_only or not tag or
                    tag[4] & model.TAG_TX or system is None or system.type != model.KIND_P25_TRUNK or
                    system.flags & model.SYS_TX):
                continue
            contact = contacts.get(channel.contact)
            profiles.append({"system": system.name, "zone": zone_name, "zone_index": index,
                             "zone_count": len(zones), "zone_size": len(active), "position": position,
                             "number": number, "name": channel.name,
                             "target": "Follow all" if channel.follow_all else
                             f"{'Unit' if contact[2] == 1 else 'TG'} {contact[1]} + RX list {channel.rx_list}" if contact else
                             f"Default TG + RX list {channel.rx_list}"})
    return profiles


def encryption_details(view):
    lines = []
    if str(view.get("p25.on")) == "1" and str(view.get("p25.enc")) in ("0", "1"):
        when = "Current voice" if str(view.get("p25.rx")) == "1" else "Last voice"
        state = "encrypted" if str(view.get("p25.enc")) == "1" else "clear"
        lines.append(f"{when}: {state}")
        dst, src = view.get("p25.dst"), view.get("p25.src")
        if dst is not None and str(dst) not in ("", "0"):
            kind = "unit" if str(view.get("p25.unit")) == "1" else "TG"
            lines.append(f"{kind} {dst}")
        if src is not None and str(src) not in ("", "0"):
            lines.append(f"source {src}")
    if str(view.get("p25t.on")) == "1":
        tg = view.get("p25t.refused_tg")
        if str(view.get("p25t.refused")) == "1" and tg is not None and str(tg) not in ("", "0"):
            lines.append(f"Last encrypted refusal: TG {tg}")
        if view.get("p25t.enc_skip") is not None:
            lines.append(f"Encrypted grants skipped: {view['p25t.enc_skip']}")
    if not lines:
        lines.append("Encryption metadata: not reported")
    lines.append("PC display only. No decryption. Algorithm/key ID not reported.")
    return "\n".join(lines)


class TgNames:
    """Talk group names from RadioReference exports (trs_tg_<sid>.csv and trs_sites_<sid>.csv in data/ beside this
    script, or OPEN25_HOME/data): the radio has no room for them. The system is the one whose sites list the control
    channel the radio holds"""

    def __init__(self):
        import csv
        import os
        base = Path(os.environ.get("OPEN25_HOME") or Path(__file__).resolve().parent) / "data"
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
        f = Path(os.environ.get("OPEN25_HOME") or Path(__file__).resolve().parent) / "data" / "radio_ids.csv"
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


def tg_name(tg, cc_hz=0):
    global TG_NAMES
    if TG_NAMES is None:
        TG_NAMES = TgNames()
    return TG_NAMES.name(tg, cc_hz)



class TrunkLog:
    """Every change of the trunking state into a log file, and the latest view as JSON next to it, so a tool can follow
    the radio while this window holds the port (logs/ beside this script, or OPEN25_HOME/logs)"""

    def __init__(self, port):
        import json
        import os
        self.json = json
        base = os.environ.get("OPEN25_HOME") or str(Path(__file__).resolve().parent)
        self.dir = Path(base) / "logs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"trunk-{port}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        self.latest = self.dir / f"trunk-{port}-latest.json"
        self.f = open(self.path, "a", buffering=1, encoding="utf-8")
        self.last = {}
        self.t0 = time.time()
        self.call_t = None
        self.call_frames = None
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
                if cur["p25t.state"] == "3":
                    self.call_frames = cur["p25v.frames"]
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
        self.log = None
        self.recorder = CallRecorder(lambda text: self.say(recording=text))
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
                self.recorder.finish()
                try:
                    self.dl.s.close()
                except Exception:
                    pass
        self.recorder.close()
        if self.log:
            self.log.close()
        self.say(link=f"disconnected from {self.port}", ok=False)

    def loop(self):
        next_shot = next_view = 0.0
        self.capture_screen()
        self.start_audio()
        expect = None
        self.reset_audio_stats()
        next_audio_report = 0.0
        self.scan = None
        self.audio_at = 0.0
        self.next_patch = 0.0
        self.patches = {}
        self.mot_enable()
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
            now = time.monotonic()
            if self.scan:
                self.scan_step(now)
                if now >= next_shot and now - self.audio_at >= 1.5:            # the screen more slowly while scanning: the link is busy
                    self.capture_screen()
                    next_shot = time.monotonic() + 1.5
                continue
            if now >= next_shot and now - self.audio_at < 1.5:
                # A screenshot holds the cable for a good part of a second, longer than the radio's audio ring
                # (640 ms): while a call plays the screen waits, so the speech isn't cut
                self.say(screen="Screen paused for audio; retaining the last image")
                next_shot = now + 0.3
            elif now >= next_shot:
                self.capture_screen()
                next_shot = time.monotonic() + 0.4      # from the end of the read: the link gets time for the rest
            elif now >= self.next_patch and now - self.audio_at >= 1.5:
                self.next_patch = now + 10.0
                self.patch_poll()
            elif now >= next_view:
                expect, v = self.read_view(expect)
                self.recorder.update_view(v)
                if self.tap:
                    audio = dict(self.audio_stats, **self.player.stats())
                    v.update({f"audio.{key}": value for key, value in audio.items()})
                    if self.log and now >= next_audio_report:
                        self.log.write("audio " + " ".join(f"{key}={value}" for key, value in audio.items()))
                        next_audio_report = now + 5.0
                if self.log:
                    self.log.feed(v)
                self.say(view=v)
                next_view = now + 0.5
            else:
                time.sleep(0.03)
        if self.tap:
            try:
                self.dl.request(CMD_SPK_TAP, bytes([TAP_STOP]))
            except Exception:
                pass

    def patch_poll(self):
        """The radio's Motorola regroup table (command 0x27): each change into the log, with talk group names"""
        try:
            _, rep = self.dl.request(CMD_P25_MOT, bytes([0]))
        except Exception:                   # noqa: BLE001 - older firmware: no table
            return
        table = {}
        at = 17
        while at + 14 <= len(rep):
            sg = struct.unpack_from("<H", rep, at)[0]
            mem = [g for g in struct.unpack_from("<6H", rep, at + 2) if g]
            if sg:
                table[sg] = tuple(mem)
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

    def command(self, what, arg=None):
        d = self.dl
        if what == "recording":
            enabled, folder = arg
            self.recorder.configure(enabled and self.tap, folder)
            if enabled and not self.tap:
                self.say(recording="Recording unavailable: PC audio tap is not active")
        elif what == "profile":
            view = d.view(["core"])
            if (view.get("codeplug") != "open-firmware" or
                    int(view.get("zone_count", -1)) != arg["zone_count"]):
                self.say(listening="Selection refused: load a snapshot matching the radio's codeplug")
                return
            self.scan = None
            d.vfo(False)
            d.zone(arg["zone_index"])
            d.zone_pos(arg["position"])
            self.say(listening=f"Requested {arg['system']} / {arg['name']}; check the live channel below")
        elif what == "scan":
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

    def read_view(self, expect):
        view = {}
        for section in ("core", "channel", "p25", "p25_trunk"):
            view.update(self.dl.view([section]))
            if self.tap:
                expect = self.read_audio(expect)
        return expect, view

    def capture_screen(self):
        try:
            info, data, stable = self.dl.screenshot(tries=1)
            if not stable:
                self.say(screen="Radio screen changing; retaining the last image")
                return False
            w, h, rows = self.rd.to_rgb(info, data, crop=True)
            rgb = b"".join(rows)
            if w <= 0 or h <= 0 or len(rgb) != w * h * 3:
                raise ValueError("incomplete radio image")
        except (self.rd.DebugLinkError, ValueError, struct.error) as error:
            message = f"Screen refresh failed; retaining the last image: {error}"
            self.say(screen=message)
            if self.log and message != getattr(self, "last_screen_error", None):
                self.log.write(message)
            self.last_screen_error = message
            return False
        self.last_screen_error = None
        self.frames.put((w, h, rgb))
        self.say(screen="Radio image updated; refresh pauses during audio")
        return True

    def start_audio(self):
        self.tap = self.player is not None
        if not self.tap:
            return
        try:
            self.dl.request(CMD_SPK_TAP, bytes([TAP_START]))
        except self.rd.DebugLinkError as error:
            if getattr(error, "status", None) == 1:
                self.tap = False
                message = f"No PC audio: radio reports an unknown speaker-tap command ({error})"
            else:
                message = f"PC audio start failed; reconnecting: {error}"
            self.say(audio=message)
            if self.log:
                self.log.write(message)
            if self.tap:
                raise
        else:
            self.say(audio="speaker tap on")
            if self.log:
                self.log.write("speaker tap started")

    def reset_audio_stats(self):
        self.audio_stats = {"tap_written_blocks": 0, "tap_dropped_blocks": 0, "tap_received_blocks": 0,
                            "tap_missing_blocks": 0, "tap_sequence_resyncs": 0,
                            "tap_max_read_ms": 0, "tap_max_poll_gap_ms": 0}
        self.last_audio_poll = None

    def play_audio(self, samples):
        self.recorder.feed(samples)
        self.player.push(samples)

    def read_audio(self, expect):
        started = time.monotonic()
        _, r = self.dl.request(CMD_SPK_TAP, bytes([TAP_READ]))
        now = time.monotonic()
        stats = self.audio_stats
        stats["tap_max_read_ms"] = max(stats["tap_max_read_ms"], round((now - started) * 1000))
        if self.last_audio_poll is not None:
            stats["tap_max_poll_gap_ms"] = max(stats["tap_max_poll_gap_ms"], round((now - self.last_audio_poll) * 1000))
        self.last_audio_poll = now
        written, dropped, n = struct.unpack_from("<IIB", r)
        stats["tap_written_blocks"], stats["tap_dropped_blocks"] = written, dropped
        stats["tap_received_blocks"] += n
        o = 9
        for _ in range(n):
            seq, pred, idx = struct.unpack_from("<IhB", r, o)
            if expect is not None and seq != expect:
                lost = (seq - expect) & 0xFFFFFFFF
                if lost < 0x80000000:
                    stats["tap_missing_blocks"] += lost
                else:
                    stats["tap_sequence_resyncs"] += 1
                if lost < 50:               # a short gap: keep the timing with silence
                    self.play_audio(self.np.zeros(160 * lost, dtype=self.np.int16))
            samples = ima_decode(pred, idx, r[o + 7:o + 87])
            if max(abs(sample) for sample in samples) > 32:
                self.audio_at = time.monotonic()    # audio flowing: the screen waits (see loop)
            self.play_audio(self.np.array(samples, dtype=self.np.int16))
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


class Console:
    """One window per radio. All windows share the process; a port is used by one window at a time"""

    open_ports = set()

    def __init__(self, app, rd, port=None, no_audio=False, scale=0):
        self.auto_scale = not scale
        self.last_frame = None
        if not scale:
            # Fit the display: the radio's 220x310 screen plus about 330 px of controls below it
            h = app.root.winfo_screenheight()
            scale = 2 if h >= 310 * 2 + 360 else 1.5 if h >= 310 * 1.5 + 330 else 1
        self.app, self.rd, self.scale, self.no_audio = app, rd, scale, no_audio
        self.link = None
        self.player = None
        self.photo = None
        self.frames, self.status = queue.Queue(), queue.Queue()
        self.win = tk.Toplevel(app.root)
        self.win.configure(bg=BG)
        self.win.title("DM-32 console")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        menu = tk.Menu(self.win)
        listening = tk.Menu(menu, tearoff=False)
        listening.add_command(label="Select programmed channel...", command=self.select_programmed_channel)
        menu.add_cascade(label="Listening", menu=listening)
        display = tk.Menu(menu, tearoff=False)
        self.scale_var = tk.DoubleVar(value=0 if self.auto_scale else self.scale)
        for label, value in (("Fit radio screen", 0), ("Radio screen 1x", 1),
                             ("Radio screen 1.5x", 1.5), ("Radio screen 2x", 2)):
            display.add_radiobutton(label=label, variable=self.scale_var, value=value,
                                    command=lambda size=value: self.set_screen_scale(size))
        menu.add_cascade(label="Display", menu=display)
        self.win.configure(menu=menu)
        self.win.geometry(f"{min(900, max(480, app.root.winfo_screenwidth() - 80))}x"
                          f"{min(760, max(400, app.root.winfo_screenheight() - 100))}")
        self.win.minsize(480, 400)
        self.win.columnconfigure(0, weight=1)
        self.win.rowconfigure(0, weight=1)
        self.viewport = tk.Canvas(self.win, bg=BG, highlightthickness=0)
        self.viewport.grid(row=0, column=0, sticky="nsew")
        vertical = tk.Scrollbar(self.win, orient="vertical", command=self.viewport.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = tk.Scrollbar(self.win, orient="horizontal", command=self.viewport.xview)
        horizontal.grid(row=1, column=0, sticky="we")
        self.viewport.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.content = tk.Frame(self.viewport, bg=BG)
        self.content.columnconfigure(0, weight=1)
        self.content_window = self.viewport.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", lambda event: self.viewport.configure(scrollregion=self.viewport.bbox("all")))
        self.viewport.bind("<Configure>", self.resize_content)

        top = tk.Frame(self.content, bg=BG)
        top.grid(row=0, column=0, columnspan=2, sticky="we", padx=12, pady=(10, 0))
        tk.Label(top, text="Port", fg=FG, bg=BG).pack(side="left")
        self.port_var = tk.StringVar()
        self.port_menu = tk.OptionMenu(top, self.port_var, "")
        self.port_menu.configure(width=24)
        self.port_menu.pack(side="left", padx=6)
        tk.Button(top, text="Refresh", command=self.refresh_ports).pack(side="left")
        tk.Button(top, text="Find radios", command=self.find).pack(side="left", padx=4)
        self.conn_btn = tk.Button(top, text="Connect", width=10, command=self.toggle)
        self.conn_btn.pack(side="left", padx=4)
        tk.Button(top, text="New window", command=lambda: app.new_console()).pack(side="left", padx=4)

        body = tk.Frame(self.content, bg=BG)
        body.grid(row=1, column=0, columnspan=2, sticky="we", padx=12, pady=12)
        body.columnconfigure(0, weight=1)
        self.display_area = tk.Frame(body, bg=BG)
        self.display_area.grid(row=0, column=0, sticky="nwe", padx=(0, 12))
        self.sidebar = tk.Frame(body, bg=BG)
        self.sidebar.grid(row=0, column=1, sticky="n")
        self.screen = tk.Label(self.display_area, text="Waiting for radio screen", fg=DIM, bg="black", bd=0)
        self.screen.pack(anchor="n")
        self.screen_status = tk.Label(self.display_area, text="Screen refresh pauses during audio", fg=DIM,
                                      bg=BG, wraplength=340, justify="left", font=("Segoe UI", 9))
        self.screen_status.pack(anchor="n", pady=(6, 0))
        self.info = tk.Label(self.content, text="", fg=FG, bg=BG, justify="left", anchor="w",
                             wraplength=700, font=("Consolas", 10))
        self.info.grid(row=2, column=0, columnspan=2, sticky="we", padx=12)
        self.linkl = tk.Label(self.content, text="pick a port and Connect", fg=DIM, bg=BG, anchor="w", justify="left",
                              wraplength=700, font=("Segoe UI", 9))
        self.linkl.grid(row=3, column=0, columnspan=2, sticky="we", padx=12, pady=(6, 8))

        pad = tk.Frame(self.sidebar, bg=BG)
        pad.pack(anchor="n")
        for r, row in enumerate(KEYPAD):
            for c, (label, name) in enumerate(row):
                b = tk.Button(pad, text=label, width=7, command=lambda n=name: self.send(n))
                b.grid(row=r, column=c, padx=2, pady=2)
                b.bind("<Button-3>", lambda e, n=name: self.send(n, rd.LONG))
        tk.Button(pad, text="Monitor", width=24, command=lambda: self.send("monitor")).grid(
            row=6, column=0, columnspan=3, pady=(6, 2))
        tk.Label(pad, text="right click: long press", fg=DIM, bg=BG, font=("Segoe UI", 8)).grid(
            row=7, column=0, columnspan=3)

        audio = tk.Frame(self.sidebar, bg=BG)
        audio.pack(anchor="n", pady=(16, 0))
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
        self.last_view = {}
        self.show_encrypted_info = tk.BooleanVar(value=getattr(app.args, "show_encrypted_info", False))
        tk.Checkbutton(audio, text="Show encrypted-call info (PC)", variable=self.show_encrypted_info,
                       command=self.update_encryption_info, fg=FG, bg=BG, selectcolor="#333",
                       activebackground=BG).grid(row=5, column=0, sticky="w")
        self.encryptionl = tk.Label(audio, text="", fg=DIM, bg=BG, wraplength=200, justify="left",
                                    font=("Segoe UI", 8))
        self.encryptionl.grid(row=6, column=0, sticky="w")
        self.update_encryption_info()
        self.show_audio_diagnostics = tk.BooleanVar(value=False)
        tk.Checkbutton(audio, text="Show audio diagnostics (PC)", variable=self.show_audio_diagnostics,
                       command=self.update_audio_diagnostics, fg=FG, bg=BG, selectcolor="#333",
                       activebackground=BG).grid(row=7, column=0, sticky="w")
        self.diagnosticsl = tk.Label(audio, text="", fg=DIM, bg=BG, wraplength=200, justify="left",
                                     font=("Segoe UI", 8))
        self.diagnosticsl.grid(row=8, column=0, sticky="w")
        self.update_audio_diagnostics()
        self.record_calls = tk.BooleanVar(value=False)
        base = Path(os.environ.get("OPEN25_HOME") or Path(__file__).resolve().parent)
        self.record_folder = tk.StringVar(value=str(base / "recordings"))
        tk.Checkbutton(audio, text="Record P25 calls (PC)", variable=self.record_calls,
                       command=self.configure_recording, fg=FG, bg=BG, selectcolor="#333",
                       activebackground=BG).grid(row=9, column=0, sticky="w", pady=(8, 0))
        tk.Button(audio, text="Recording folder...", command=self.choose_recording_folder).grid(
            row=10, column=0, sticky="w", pady=4)
        self.recordingl = tk.Label(audio, text="Recording off. Saved speech uses a medium level, independent of PC volume.",
                                   fg=DIM, bg=BG, wraplength=200, justify="left", font=("Segoe UI", 8))
        self.recordingl.grid(row=11, column=0, sticky="w")

        self.build_scan()
        self.win.bind("<Key>", self.on_key)
        self.refresh_ports(prefer=port)
        if port:
            self.connect()
        self.poll()

    # --- P25 scan ---

    def configure_recording(self):
        if self.link:
            self.cmd("recording", (self.record_calls.get(), self.record_folder.get()))
        else:
            self.recordingl.configure(text="Recording armed for next connection" if self.record_calls.get() else
                                      "Recording off")

    def choose_recording_folder(self):
        from tkinter import filedialog
        folder = filedialog.askdirectory(parent=self.win, title="Recording folder",
                                         initialdir=str(Path(self.record_folder.get()).parent), mustexist=True)
        if folder:
            self.record_folder.set(folder)
            self.configure_recording()
            self.recordingl.configure(text=f"Recording folder: {folder}. Saved speech uses a medium level.")

    def resize_content(self, event):
        if getattr(self, "last_frame", None) and self.auto_scale:
            self.draw_screen(*self.last_frame)
        self.viewport.itemconfigure(self.content_window, width=max(event.width, self.content.winfo_reqwidth()))
        if hasattr(self, "info"):
            self.info.configure(wraplength=max(300, event.width - 32))
            self.linkl.configure(wraplength=max(300, event.width - 32))

    def set_screen_scale(self, scale):
        self.auto_scale = not scale
        self.scale = scale or 1
        if self.last_frame:
            self.draw_screen(*self.last_frame)

    def draw_screen(self, w, h, rgb):
        if w <= 0 or h <= 0 or len(rgb) != w * h * 3:
            self.screen_status.configure(text="Incomplete image ignored; retaining the last radio image")
            return
        photo = tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + rgb, format="PPM")
        if self.auto_scale:
            numerator, denominator = fit_screen_zoom(w, h,
                max(1, self.viewport.winfo_width() - self.sidebar.winfo_reqwidth() - 48),
                max(1, self.viewport.winfo_height() - 220))
        else:
            zoom = Fraction(str(self.scale)).limit_denominator(4)
            numerator, denominator = zoom.numerator, zoom.denominator
        if numerator != 1:
            photo = photo.zoom(numerator)
        if denominator != 1:
            photo = photo.subsample(denominator)
        self.last_frame = (w, h, rgb)
        self.photo = photo
        self.screen.configure(image=photo, text="", width=photo.width(), height=photo.height())

    def select_programmed_channel(self):
        from tkinter import filedialog, messagebox, ttk
        import cpmodel as model
        dialog = tk.Toplevel(self.win)
        dialog.title("Select a programmed trunking channel")
        dialog.geometry("760x440")
        dialog.minsize(500, 320)
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(2, weight=1)
        controls = ttk.Frame(dialog, padding=8)
        controls.grid(row=0, column=0, sticky="we")
        system = tk.StringVar(value="All systems")
        search = tk.StringVar()
        system_menu = ttk.Combobox(controls, textvariable=system, values=["All systems"], state="readonly", width=20)
        system_menu.pack(side="left", padx=4)
        ttk.Label(controls, text="Filter:").pack(side="left")
        ttk.Entry(controls, textvariable=search).pack(side="left", fill="x", expand=True, padx=4)
        note = ttk.Label(dialog, text="Load the same codeplug snapshot currently installed on the radio.",
                         wraplength=480, padding=8)
        note.grid(row=1, column=0, sticky="we")
        table = ttk.Treeview(dialog, columns=("system", "zone", "channel", "target"), show="headings")
        for name in ("system", "zone", "channel", "target"):
            table.heading(name, text=name.title())
            table.column(name, width=150, minwidth=70)
        table.grid(row=2, column=0, sticky="nsew", padx=(8, 0))
        scrollbar = ttk.Scrollbar(dialog, orient="vertical", command=table.yview)
        scrollbar.grid(row=2, column=1, sticky="ns")
        table.configure(yscrollcommand=scrollbar.set)
        profiles = []

        def refresh(*args):
            table.delete(*table.get_children())
            term = search.get().casefold().strip()
            for index, profile in enumerate(profiles):
                if system.get() != "All systems" and profile["system"] != system.get():
                    continue
                values = tuple(profile[key] for key in ("system", "zone", "name", "target"))
                if not term or term in " ".join(values).casefold():
                    table.insert("", "end", iid=str(index), values=values)

        def load():
            path = filedialog.askopenfilename(parent=dialog, title="Open installed codeplug snapshot",
                                             filetypes=[("Codeplug image", "*.bin"), ("All files", "*.*")])
            if not path:
                return
            try:
                if Path(path).stat().st_size != model.IMAGE_SIZE:
                    raise ValueError(f"Expected a {model.IMAGE_SIZE}-byte codeplug image")
                loaded = listening_profiles(model.Codeplug.load(path))
            except (OSError, ValueError, model.CodeplugError) as error:
                messagebox.showerror("Cannot load codeplug", str(error), parent=dialog)
                return
            profiles[:] = loaded
            system_menu.configure(values=["All systems"] + sorted({p["system"] for p in profiles}))
            system.set("All systems")
            refresh()
            note.configure(text=f"{len(profiles)} receive-only P25 trunking profiles. A profile may include an RX group "
                                "list; it is not necessarily a single-talkgroup hold. No codeplug writes.")

        def monitor():
            selected = table.selection()
            if not selected:
                return
            if not self.link:
                messagebox.showinfo("Not connected", "Connect the radio first.", parent=dialog)
                return
            profile = profiles[int(selected[0])]
            if messagebox.askyesno("Select radio channel", f"Select {profile['system']} / {profile['name']}?\n\n"
                                  "This changes the radio's selected channel and ends a frequency sweep. "
                                  "Trunk following uses the channel's saved settings.\n\n"
                                  "Confirm this snapshot matches the installed codeplug. "
                                  "A stale snapshot can select a different channel. No firmware or codeplug is written.",
                                  parent=dialog):
                self.cmd("profile", dict(profile))

        buttons = ttk.Frame(dialog, padding=8)
        buttons.grid(row=3, column=0, sticky="we")
        ttk.Button(buttons, text="Load codeplug snapshot...", command=load).pack(side="left")
        ttk.Button(buttons, text="Monitor selected", command=monitor).pack(side="right")
        system.trace_add("write", refresh)
        search.trace_add("write", refresh)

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
        box = tk.LabelFrame(self.content, text=" P25 scan ", fg=FG, bg=BG)
        self.scan_box = box
        self.scan_shown = False
        self.scan_btn = tk.Button(self.content, text="Show P25 scan", command=self.toggle_scan)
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
        if not self.no_audio and self.player is None:
            try:
                import numpy as np
                import sounddevice as sd
                self.player = Player(sd, np)
                self.audiol.configure(text="waiting for the radio")
            except Exception as e:
                self.audiol.configure(text=f"no audio on this PC: {e}")
        Console.open_ports.add(port)
        self.link = Link(self.rd, port, self.player, self.frames, self.status)
        self.link.start()
        self.link.keys.put(("cmd", "recording", (self.record_calls.get(), self.record_folder.get())))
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
        self.win.title("DM-32 console")
        self.linkl.configure(text=f"disconnected from {link.port}", fg=DIM)
        self.last_view = {}
        self.update_encryption_info()
        self.update_audio_diagnostics()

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
        frame = None
        try:
            while True:
                frame = self.frames.get_nowait()
        except queue.Empty:
            pass
        if frame:
            self.draw_screen(*frame)
        try:
            while True:
                self.show(self.status.get_nowait())
        except queue.Empty:
            pass
        if self.player:
            self.player.gain = self.vol.get() / 100.0
            self.player.muted = self.muted.get()
            self.meter.coords(self.bar, 0, 0, int(200 * min(1.0, self.player.level)), 8)
        self.win.after(50, self.poll)

    def update_audio_diagnostics(self):
        if not self.show_audio_diagnostics.get():
            self.diagnosticsl.grid_remove()
            return
        v = self.last_view
        text = (f"Tap drops: {v.get('audio.tap_dropped_blocks', '?')} blocks; "
                f"missing: {v.get('audio.tap_missing_blocks', '?')}\n"
                f"Max read / poll gap: {v.get('audio.tap_max_read_ms', '?')} / "
                f"{v.get('audio.tap_max_poll_gap_ms', '?')} ms\n"
                f"PC queue: {v.get('audio.pc_queue_ms', '?')} ms; "
                f"discarded: {v.get('audio.pc_discarded_samples', '?')} samples\n"
                f"Buffer dry: {v.get('audio.pc_buffer_runs_dry', '?')} (includes call endings)\n"
                f"Output underflows: {v.get('audio.pc_output_underflows', '?')}\n"
                "Tap counters reset on reconnect; PC counters reset when the player is created.")
        self.diagnosticsl.configure(text=text)
        self.diagnosticsl.grid()

    def update_encryption_info(self):
        if self.show_encrypted_info.get():
            self.encryptionl.configure(text=encryption_details(self.last_view))
            self.encryptionl.grid()
        else:
            self.encryptionl.grid_remove()

    def show(self, kv):
        if "screen" in kv:
            self.screen_status.configure(text=kv["screen"])
        if "recording" in kv:
            self.recordingl.configure(text=kv["recording"])
        if "link" in kv and (self.link or not kv.get("ok", True)):
            self.linkl.configure(text=kv["link"], fg=FG if kv.get("ok") else BAD)
            if not kv.get("ok", True):
                self.last_view = {}
                self.update_encryption_info()
                self.update_audio_diagnostics()
        if "listening" in kv:
            self.linkl.configure(text=kv["listening"], fg=FG)
        if "audio" in kv:
            self.audiol.configure(text=kv["audio"])
        if "logfile" in kv:
            self.audiol.configure(text=self.audiol.cget("text") + "   log: " + kv["logfile"])
        self.scan_show(kv)
        if "found" in kv:
            hits = kv["found"]
            if hits:
                self.refresh_ports(prefer=hits[0])
                self.linkl.configure(text="radio found on " + ", ".join(hits) + ": press Connect", fg=FG)
            else:
                self.linkl.configure(text="no radio answered on " + ", ".join(kv["searched"]) +
                                     " (is it on, with Open25 firmware, and the port not open elsewhere?)", fg=BAD)
        if "view" in kv:
            v = kv["view"]
            self.last_view = dict(v)
            self.update_encryption_info()
            self.update_audio_diagnostics()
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


class App:
    def __init__(self, rd, args):
        self.rd, self.args = rd, args
        self.root = tk.Tk()
        self.root.withdraw()            # every console is a Toplevel; the hidden root keeps Tk alive
        self.consoles = []

    def new_console(self, port=None):
        self.consoles.append(Console(self, self.rd, port, self.args.no_audio, self.args.scale))

    def closed(self, c):
        self.consoles.remove(c)
        if not self.consoles:
            self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", action="append",
                    help="connect to this port at start; give it again for more radios, each in its own window")
    ap.add_argument("--scale", type=float, default=0, help="screen zoom (1, 1.5, 2); default: what fits the display")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--show-encrypted-info", action="store_true",
                    help="show receive-only encryption metadata (no decryption)")
    ap.add_argument("--rfoundry-tools")
    a = ap.parse_args()
    rd = find_debuglink(a.rfoundry_tools)
    app = App(rd, a)
    for p in a.port or [None]:
        app.new_console(p)
    app.root.mainloop()


if __name__ == "__main__":
    main()

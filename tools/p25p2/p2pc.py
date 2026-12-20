# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""P25 Phase 2 on the PC: the radio receives, this decodes (docs/p25-phase2.md 6).

The radio, following a trunked system with CONFIG_P25_PHASE2, demodulates each two-slot (TDMA) voice channel it is
sent to and hands every slot's 180 dibits to the debug link's Phase 2 slot tap (command 0x61). This reads them over
the K1 cable and does the rest: descrambling with the system's WACN / system ID / NAC (the radio reports them),
DUIDs, the FACCH / SACCH MAC (call start, talker, talk group, encryption, end) and the voice frames.

Voice: the 72-bit frames are DMR's AMBE+2 3600x2450 layout. ambe.py corrects them and mbelib (ISC licence, built as
p2mbe.dll by the p25p2-mbe workflow, tools/p25p2/mbe) turns them into speech: --play to the speakers (numpy and
sounddevice), --wav FILE to a file. --frames FILE writes each frame too (hex, one a line). The radio also plays the
call through its own codec.

  python p2pc.py --port COM17 --play                watch the radio and hear the calls
  python p2pc.py --replay capture.wav --seed BEE00,164,16E [--slot 0]   offline, a discriminator recording through
                                                    the firmware's exact demodulator (p2rx_mirror.py)
"""
import argparse
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_model = {}
exec(open(HERE / "p2model.py").read().split("if __name__ == '__main__':")[0], _model)
rs_decode, crc16_op, crc12_check, lfsr_bits = (_model[k] for k in ("rs_decode", "crc16_op", "crc12_check", "lfsr_bits"))
duid_decode, DUID_POS, acch = _model["duid_decode"], _model["DUID_POS"], _model["acch"]

CMD_P2_TAP = 0x61
TAP_STATUS, TAP_READ, TAP_STOP = 0, 2, 3
REC = 4 + 1 + 1 + 45
DUID_NAME = {0: "4V", 3: "SACCH", 4: "LCCH", 6: "2V", 9: "FACCH", 12: "SACCH-u", 13: "LCCH-u", 15: "FACCH-u"}
SCRAMBLED = {0, 3, 4, 6, 9}
MAC_NAME = {0: "SIGNAL", 1: "PTT", 2: "END_PTT", 3: "IDLE", 4: "ACTIVE", 6: "HANGTIME"}
VOICE_AT = (21, 58, 106, 143)


def slot_chan(pos):
    return 1 if pos == 10 or (pos < 10 and pos & 1) else 0


class Decoder:
    """One system's Phase 2 slots in (dibits as received, superframe place), events and voice frames out"""

    def __init__(self, wacn, sysid, nac, chan=None, out=print, frames=None, voice=None):
        self.mask = lfsr_bits(wacn, sysid, nac, 4320)
        self.chan, self.out, self.frames, self.voice = chan, out, frames, voice
        self.n = dict(slots=0, unknown=0, voice=0, mac_ok=0, mac_bad=0, duid_bad=0)
        self.calls = {}           # chan -> {src, tg, alg, frames}

    def descramble(self, d, pos):
        d = list(d)
        for k in range(20, 180):
            if k in (20, 57, 142, 179):
                continue
            b = pos * 360 + 2 * k - 20
            d[k] ^= (self.mask[b] << 1) | self.mask[b + 1]
        return d

    def slot(self, dib, pos, t=None):
        self.n["slots"] += 1
        if pos is None or pos == 0xFF:
            self.n["unknown"] += 1
            return
        ch = slot_chan(pos)
        if self.chan is not None and ch != self.chan:
            return
        dcw = 0
        for p in DUID_POS:
            dcw = dcw << 2 | dib[p]
        duid, _ = duid_decode(dcw)
        if duid < 0:
            self.n["duid_bad"] += 1
            return
        d = self.descramble(dib, pos) if duid in SCRAMBLED else list(dib)
        call = self.calls.setdefault(ch, dict(src=0, tg=0, alg=0x80, frames=0, live=False))
        if duid in (0, 6):
            for k in range(4 if duid == 0 else 2):
                frame = bytes(((d[VOICE_AT[k] + 4 * j] << 6) | (d[VOICE_AT[k] + 4 * j + 1] << 4) |
                               (d[VOICE_AT[k] + 4 * j + 2] << 2) | d[VOICE_AT[k] + 4 * j + 3]) for j in range(9))
                self.n["voice"] += 1
                call["frames"] += 1
                if not call["live"]:
                    call["live"] = True
                    self.out(f"ch{ch} voice (talk group {call['tg']}, source {call['src']}, "
                             f"{'clear' if call['alg'] in (0, 0x80) else 'ENCRYPTED alg %02X' % call['alg']})")
                if self.frames:
                    self.frames.write(f"{t if t is not None else time.time():.3f} {ch} {frame.hex()}\n")
                if self.voice and call["alg"] in (0, 0x80):
                    self.voice.frame(ch, frame)
        elif duid in (3, 9, 12, 15, 4, 13):
            bits, res = acch(d, duid in (9, 15), duid in (4, 13))
            if res != "ok":
                self.n["mac_bad"] += 1
                return
            self.n["mac_ok"] += 1
            by = bytes(int("".join(map(str, bits[i:i + 8])).ljust(8, "0"), 2) for i in range(0, len(bits) - 7, 8))
            op = by[0] >> 5
            if op == 1:
                call.update(alg=by[10], src=int.from_bytes(by[13:16], "big"), tg=int.from_bytes(by[16:18], "big"),
                            frames=0, live=False)
                self.out(f"ch{ch} MAC_PTT talk group {call['tg']} source {call['src']} alg {call['alg']:02X} key "
                         f"{int.from_bytes(by[11:13], 'big'):04X}")
                if self.voice:
                    self.voice.start(ch)
            elif op in (2, 3):
                if call["live"] or op == 2:
                    self.out(f"ch{ch} {MAC_NAME[op]} after {call['frames']} frames ({call['frames'] * 20} ms)")
                call.update(live=False, frames=0)

    def summary(self):
        return " ".join(f"{k}={v}" for k, v in self.n.items())


class Voice:
    """Frames -> speech (ambe.py, mbelib) -> the speakers and/or a WAV file. One decoder state a logical channel"""

    def __init__(self, play=False, wav=None, lib=None):
        import ambe
        self.ambe = ambe
        self.vocs = {}
        self.lib = lib
        self.wav = None
        self.player = None
        self.frames = self.bad = 0
        if wav:
            import wave
            self.wav = wave.open(wav, "wb")
            self.wav.setnchannels(1)
            self.wav.setsampwidth(2)
            self.wav.setframerate(8000)
        if play:
            import numpy as np
            import sounddevice as sd
            sys.path.insert(0, str(HERE.parent))
            import radio_console as rcp  # its jitter-buffered 8 kHz Player
            self.np = np
            self.player = rcp.Player(sd, np)

    def _voc(self, ch):
        if ch not in self.vocs:
            self.vocs[ch] = self.ambe.Vocoder(self.lib)
        return self.vocs[ch]

    def start(self, ch):
        self._voc(ch).reset()

    def frame(self, ch, frame):
        pcm, errs, bad = self._voc(ch).frame(frame)
        self.frames += 1
        self.bad += bad
        data = struct.pack("<160h", *pcm)
        if self.wav:
            self.wav.writeframes(data)
        if self.player:
            self.player.push(self.np.frombuffer(data, dtype=self.np.int16))

    def close(self):
        if self.wav:
            self.wav.close()


def find_debuglink(extra):
    for d in ([Path(extra)] if extra else []) + [HERE.parent.parent / "build/upstream/tools", Path("C:/o25/upstream/tools")]:
        if (d / "rfoundry_debug.py").is_file():
            sys.path.insert(0, str(d))
            import rfoundry_debug
            return rfoundry_debug
    raise SystemExit("rfoundry_debug.py not found: prepare the source (tools/prepare_upstream.py) or pass --rfoundry-tools")


def unpack(b):
    return [(b[i // 4] >> (6 - 2 * (i % 4))) & 3 for i in range(180)]


def live(args):
    rd = find_debuglink(args.rfoundry_tools)
    dl = rd.DebugLink(args.port)
    dec, seed, expect = None, None, None
    voice = Voice(args.play, args.wav, args.mbe) if (args.play or args.wav) else None
    print("waiting for a two-slot voice channel (the radio must be on a trunked P25 channel)")
    last_status = 0
    try:
        while True:
            now = time.monotonic()
            if now - last_status > 1.0:
                _, r = dl.request(CMD_P2_TAP, bytes([TAP_STATUS]))
                on, slot, wacn, sysid, nac, hz, tg, written, dropped = struct.unpack_from("<BBIHHIHII", r)
                last_status = now
                if on and (wacn, sysid, nac) != seed and wacn < (1 << 20):
                    seed = (wacn, sysid, nac)
                    dec = Decoder(wacn, sysid, nac, None if args.both else slot, frames=args.frames, voice=voice)
                    print(f"system WACN {wacn:05X} sysid {sysid:03X} NAC {nac:03X}; on {hz / 1e6:.5f} MHz slot {slot}, "
                          f"talk group {tg}")
            _, r = dl.request(CMD_P2_TAP, bytes([TAP_READ]))
            written, dropped, n = struct.unpack_from("<IIB", r)
            o = 9
            for _ in range(n):
                seq, pos, errs = struct.unpack_from("<IBb", r, o)
                if expect is not None and seq != expect:
                    print(f"({(seq - expect) & 0xFFFFFFFF} slots lost on the cable)")
                expect = (seq + 1) & 0xFFFFFFFF
                if dec:
                    dec.slot(unpack(r[o + 6:o + 6 + 45]), pos)
                o += REC
            time.sleep(0.1 if n < 10 else 0.0)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            dl.request(CMD_P2_TAP, bytes([TAP_STOP]))
        except Exception:
            pass
        if dec:
            print(dec.summary())
        if voice:
            print(f"voice frames {voice.frames}, C0 failed {voice.bad}")
            voice.close()


def replay(args):
    import numpy as np
    sys.argv = [sys.argv[0]]
    import p2rx_mirror as m
    wacn, sysid, nac = (int(v, 16) for v in args.seed.split(","))
    voice = Voice(False, args.wav, args.mbe) if args.wav else None
    dec = Decoder(wacn, sysid, nac, args.slot, frames=args.frames, voice=voice)
    if args.tap:
        # the radio's own tap samples (the console's raw Phase 2 capture): as its receiver got them
        import wave
        with wave.open(args.replay, "rb") as w:
            s8 = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.int64)
    else:
        x, fs = m.load(args.replay)
        x = x - x.mean()
        xf = m.butter_lp(x, 3000, fs, 4)
        s8 = np.interp(np.arange(0, len(xf) - 2, fs / 8000), np.arange(len(xf)), xf)
        s8 = np.clip(np.round(s8 / np.std(s8) * 3000), -32768, 32767)
    rx = m.Rx(lambda d, pos: dec.slot(d, 0xFF if pos is None else pos, 0.0))
    rx.feed(s8)
    print(dec.summary(), rx.st)
    if voice:
        voice.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="the radio's K1 cable port (COM17)")
    ap.add_argument("--rfoundry-tools", help="folder with RadioFoundry's rfoundry_debug.py")
    ap.add_argument("--both", action="store_true", help="decode both logical channels, not only the granted slot")
    ap.add_argument("--frames", type=argparse.FileType("w"), help="write each voice frame: time, channel, 72-bit hex")
    ap.add_argument("--play", action="store_true", help="play the calls (mbelib; numpy and sounddevice)")
    ap.add_argument("--wav", help="write the calls' speech to this WAV (8 kHz mono)")
    ap.add_argument("--mbe", help="the AMBE+2 decoder library (default: p2mbe.dll / libp2mbe.so beside ambe.py)")
    ap.add_argument("--replay", help="a WAV of discriminator audio, decoded offline")
    ap.add_argument("--seed", default="BEE00,164,16E", help="WACN,SYSID,NAC in hex for --replay (default: RMR)")
    ap.add_argument("--slot", type=int, help="--replay: only this logical channel")
    ap.add_argument("--tap", action="store_true", help="--replay: the WAV is the radio's own 8 kHz tap (a raw capture, "
                    "r15-trunk-dev24): no filtering or resampling")
    args = ap.parse_args()
    if args.replay:
        replay(args)
    elif args.port:
        live(args)
    else:
        ap.error("--port or --replay")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Open25: the channel announcements' voice pack (overlay/core/voice/voice_pack.h).

    python tools/voice_pack.py make [OUT.bin] [--voice NAME] [--rate N] [--library DIR] [--half]
                                     speak each word with Windows' own voices, then add the library's channel clips
                                     (the codeplug editor's Voice tab keeps it: DIR/voice.json and its WAVs)
    python tools/voice_pack.py voices                                     list the voices Windows has
    python tools/voice_pack.py send PORT [PACK.bin]                       write it to the radio over the CPS link
    python tools/voice_pack.py check PACK.bin                             print what a pack holds

A channel with its own clip says it in place of "Channel n". The pack is 8 kHz u-law (--half: 4 kHz, slower and twice the room, firmware dev75 or later), one clip per word, at 0xE80000 in the data flash (256 KB).
Nothing here transmits: the radio plays the words through its speaker at the beep level.
"""
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))

VP_ADDR = 0xE80000
VP_AREA = 0x40000
VP_DATA_OFF = 0x1000          # data starts a sector after the header
VP_MAGIC = 0x5635324F
VP_VERSION = 2               # 2: the channel map at VP_MAP_OFF
VP_WORDS_MAX = 255
VP_MAP_OFF = 0x800
VP_MAP_MAX = 500
VP_MAP_NUMBER = 0x8000    # a map word with this bit: the clip, then the number its channel name ends in (dev76)
VP_FMT_ULAW = 1
RATE = 8000
HDR = struct.Struct("<IHHHHII")   # 20 bytes

# In voice_pack.h's enum order (VPW_*)
WORDS = (["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
          "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
          "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
          "channel", "zone", "point", "megahertz", "V F O"])
DEFAULT_OUT = Path(__file__).resolve().parent / "voice_pack.bin"


def speak_texts(texts, voice=None, rate=1):
    """Each text to a WAV with System.Speech (PowerShell) -> [path]"""
    tmp = Path(tempfile.mkdtemp(prefix="o25vp_"))
    lines = ["Add-Type -AssemblyName System.Speech",
             "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
             f"$s.Rate = {int(rate)}",
             "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050, "
             "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)"]
    if voice:
        lines.append("$s.SelectVoice('" + voice.replace("'", "''") + "')")
    paths = []
    for i, t in enumerate(texts):
        p = tmp / f"{i:03d}.wav"
        paths.append(p)
        lines += [f"$s.SetOutputToWaveFile('{p}', $f)", "$s.Speak('" + str(t).replace("'", "''") + "')"]
    lines.append("$s.Dispose()")
    ps = tmp / "say.ps1"
    ps.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return paths


def speak_all(voice=None, rate=1):
    """Each built-in word to a WAV -> {word: path}"""
    return dict(zip(WORDS, speak_texts(WORDS, voice, rate)))


def trim(a, floor=0.08, pad=0.03):
    """Cut the silence before and after (keeping pad seconds): where a 10 ms envelope stays below floor of the peak"""
    import numpy as np
    a = np.asarray(a, dtype=np.float64)
    if len(a) == 0:
        return a
    a = a - float(np.median(a))         # a DC offset reads as sound
    env = np.convolve(np.abs(a), np.ones(80) / 80, mode="same")
    quiet = float(np.percentile(env, 10))   # the noise floor (hiss)
    loud = np.nonzero(env > quiet + floor * max(1e-6, float(np.max(env)) - quiet))[0]
    if len(loud) == 0:
        return a
    p = int(pad * RATE)
    return a[max(0, loud[0] - p):loud[-1] + p]


def load_audio(path):
    """Any audio file -> mono float samples at 8 kHz. WAV directly; MP3, M4A, OGG, FLAC ... through ffmpeg (on PATH)"""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        try:
            return to_radio(*load_native(path))
        except Exception:
            pass        # a WAV kind the reader doesn't know (float, ADPCM): ffmpeg below
    import shutil
    ff = shutil.which("ffmpeg")
    if not ff:
        raise ValueError(f"{path.name}: only WAV files can be read without ffmpeg. Install ffmpeg "
                         "(winget install ffmpeg) or save the file as WAV.")
    tmp = Path(tempfile.mkdtemp(prefix="o25vp_")) / "in.wav"
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", "16000",
                        "-sample_fmt", "s16", str(tmp)], capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise ValueError(f"{path.name}: ffmpeg couldn't read it: {r.stderr.strip()[:300]}")
    return to_radio(*load_native(tmp))


def load_native(path):
    """A 16-bit WAV -> (mono float samples, rate) without resampling"""
    import numpy as np
    import wave
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        return load_wav(path)[0], RATE
    a = np.frombuffer(raw, "<i2").astype(np.float64) / 32768
    return a.reshape(-1, ch).mean(axis=1), rate


def to_radio(a, rate):
    """Speech -> 8 kHz for the radio's small speaker: a windowed-sinc low-pass at 3.5 kHz (no aliasing hiss),
    exact resampling, a 300 Hz high-pass (the speaker can't make lows; they only eat level), a little presence
    lift and soft compression so the words are clear at beep level"""
    import numpy as np
    a = np.asarray(a, dtype=np.float64)
    if len(a) == 0:
        return a
    a = a - a.mean()
    if rate != RATE:      # FFT resampling: everything above 3.5 kHz removed with a short taper, exact rate change
        m = int(round(len(a) * RATE / rate))
        F = np.fft.rfft(a)
        f = np.fft.rfftfreq(len(a), 1 / rate)
        F *= np.clip((3800.0 - f) / 300.0, 0, 1)
        k = m // 2 + 1
        G = np.zeros(k, dtype=complex)
        G[:min(k, len(F))] = F[:min(k, len(F))]
        a = np.fft.irfft(G, m) * (m / len(a))
    # 300 Hz high-pass (2nd order) and +4 dB shelf around 2-3.5 kHz, done in the frequency domain
    n = 1 << int(np.ceil(np.log2(len(a) + 256)))
    f = np.fft.rfftfreq(n, 1 / RATE)
    hp = (f / 300.0) ** 4 / (1 + (f / 300.0) ** 4)
    shelf = 1 + 0.6 * np.clip((f - 1500.0) / 1000.0, 0, 1)
    a = np.fft.irfft(np.fft.rfft(a, n) * hp * shelf, n)[:len(a)]
    peak = float(np.max(np.abs(a))) or 1.0
    a = a / peak
    return np.tanh(2.2 * a) / np.tanh(2.2)      # soft compression: quiet syllables come up, peaks stay below 1


MAX_CLIP_S = 4.0


def prepare(a, max_s=MAX_CLIP_S):
    """Trimmed, levelled to 90 %, at most max_s seconds"""
    return prepare_ex(a, max_s)[0]


def prepare_ex(a, max_s=MAX_CLIP_S):
    """prepare() -> (samples, seconds cut off the end: 0 when it fitted)"""
    import numpy as np
    a = trim(np.asarray(a, dtype=np.float64))
    cut = max(0.0, len(a) / RATE - max_s)
    a = a[:int(max_s * RATE)]
    if len(a):
        a = a * (0.9 / max(1e-4, float(np.max(np.abs(a)))))
    return a, cut


def save_wav8k(a, path):
    """8 kHz 16-bit mono WAV (a clip of the Voice tab's library)"""
    import numpy as np
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())


def half_rate(a):
    """8 kHz samples -> 4 kHz (a pack the radio plays at half rate: twice the speech in the same room): FFT
    low-pass at 1.9 kHz, every second sample"""
    import numpy as np
    a = np.asarray(a, dtype=np.float64)
    if len(a) < 2:
        return a[::2]
    F = np.fft.rfft(a)
    f = np.fft.rfftfreq(len(a), 1 / RATE)
    F *= np.clip((2000.0 - f) / 200.0, 0, 1)
    return np.fft.irfft(F, len(a))[::2]


def build(clips, cmap=(), rate=RATE):
    """clips: u-law bytes per word (WORDS order, then the channels' own clips); cmap: (codeplug channel number,
    word) pairs -> the pack image (version 2)"""
    if len(clips) > VP_WORDS_MAX:
        raise ValueError(f"{len(clips)} clips, the radio takes {VP_WORDS_MAX}")
    cmap = sorted(set(cmap))
    if len(cmap) > VP_MAP_MAX:
        raise ValueError(f"{len(cmap)} channels with clips, the radio takes {VP_MAP_MAX}")
    data = bytearray()
    table = []
    for c in clips:
        table.append((len(data), len(c)) if c else (0, 0))
        data += c
    if len(data) > VP_AREA - VP_DATA_OFF:
        raise ValueError(f"the clips come to {len(data) / rate:.1f} s ({len(data)} bytes); the radio has room for "
                         f"{(VP_AREA - VP_DATA_OFF) / rate:.1f} s. Shorten or remove some.")
    head = HDR.pack(VP_MAGIC, VP_VERSION, len(clips), rate, VP_FMT_ULAW, len(data), zlib.crc32(data) & 0xFFFFFFFF)
    for off, n in table:
        head += struct.pack("<II", off, n)
    img = bytearray(b"\xff" * VP_DATA_OFF)
    img[:len(head)] = head
    m = struct.pack("<HH", len(cmap), 0) + b"".join(struct.pack("<HH", ch, w) for ch, w in cmap)
    img[VP_MAP_OFF:VP_MAP_OFF + len(m)] = m
    return bytes(img + data)


# ── the Voice tab's library: clips (8 kHz WAVs) in a folder, voice.json saying which channels each one is for ──
def lib_load(folder):
    import json
    p = Path(folder) / "voice.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("voice", "")
    d.setdefault("rate", 1)
    d.setdefault("clips", [])
    d.setdefault("half", False)     # True: the pack is built at 4 kHz (firmware dev75 or later)
    return d


def lib_save(folder, d):
    import json
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / "voice.json").write_text(json.dumps(d, indent=1), encoding="utf-8")


DATA_MAX = VP_AREA - VP_DATA_OFF       # bytes of speech the radio holds (u-law: one byte a sample)


def clip_bytes(folder, c):
    """A library clip's exact size in the pack (its sample count)"""
    if c.get("samples"):
        return int(c["samples"])
    import wave
    try:
        with wave.open(str(Path(folder) / c["file"]), "rb") as w:
            return w.getnframes()
    except (OSError, EOFError, wave.Error):
        return int(round(c.get("secs", 0) * RATE))


def builtin_bytes(folder, voice=None, rate=2, speak=True):
    """The built-in words' size for this voice (cached in voice.json once spoken). None when not known yet and
    speak is False"""
    d = lib_load(folder)
    key = f"{voice or ''}|{rate}"
    have = d.get("builtin", {})
    if key in have:
        return int(have[key])
    if not speak:
        return None
    paths = speak_all(voice, rate)
    n = sum(len(prepare(to_radio(*load_native(paths[w])))) for w in WORDS)
    d = lib_load(folder)
    d.setdefault("builtin", {})[key] = n
    lib_save(folder, d)
    return n


def room(half=False):
    """The radio's speech room in 8 kHz samples: a 4 kHz pack stores one byte per two of them, so twice as many"""
    return DATA_MAX * 2 if half else DATA_MAX


def lib_usage(folder, d, builtin):
    """-> (8 kHz samples used, samples the radio holds, problems [text]) for the clips attached to channels.
    Counted in 8 kHz samples either way (seconds = n / RATE); a 4 kHz library ("half") holds twice the samples"""
    cap = room(d.get("half"))
    used = builtin or 0
    words = len(WORDS)
    owner = {}
    dups = []
    for c in d["clips"]:
        chs = c.get("channels") or []
        if not chs:
            continue
        used += clip_bytes(folder, c)
        words += 1
        for ch in chs:
            if int(ch) in owner:
                dups.append((int(ch), owner[int(ch)], c["name"]))
            owner[int(ch)] = c["name"]
    probs = []
    if used > cap:
        probs.append(f"{(used - cap) / RATE:.1f} s over the radio's room: shorten or detach clips")
    if words > VP_WORDS_MAX:
        probs.append(f"{words - VP_WORDS_MAX} clips too many (the radio takes {VP_WORDS_MAX - len(WORDS)})")
    if len(owner) > VP_MAP_MAX:
        probs.append(f"{len(owner)} channels with clips (the radio takes {VP_MAP_MAX})")
    for ch, a, b in dups:
        probs.append(f"channel {ch} is in both \"{a}\" and \"{b}\" (\"{b}\" wins)")
    return used, cap, probs


def make(out, voice=None, rate=1, library=None, log=print, half=None):
    """The built-in words spoken by Windows, then the library's clips (library: its folder) -> the pack file.
    half: build at 4 kHz; None takes the library's own setting"""
    import numpy as np
    if half is None:
        half = bool(library and lib_load(library).get("half"))
    paths = speak_all(voice, rate)
    hr = half_rate if half else (lambda a: a)
    words = [prepare(to_radio(*load_native(paths[w]))) for w in WORDS]
    clips = [ulaw_encode(hr(a)) for a in words]
    if library:
        d = lib_load(library)
        d.setdefault("builtin", {})[f"{voice or ''}|{rate}"] = sum(len(a) for a in words)    # 8 kHz samples
        lib_save(library, d)
    cmap = []
    extra = 0
    if library:
        d = lib_load(library)
        for c in d["clips"]:
            if not c.get("channels"):
                continue        # attached to no channel: not sent
            a = load_wav(Path(library) / c["file"])[0]
            word = len(clips)
            clips.append(ulaw_encode(hr(np.asarray(a))))
            flag = VP_MAP_NUMBER if c.get("numbered") else 0    # "Fireground" + "eight" for FG 08 (dev76)
            cmap += [(int(ch), word | flag) for ch in c["channels"]]
            extra += 1
    seen = {}
    for ch, w in cmap:
        seen[ch] = w            # a channel in two clips: the later one
    img = build(clips, seen.items(), RATE // 2 if half else RATE)
    Path(out).write_bytes(img)
    secs = sum(len(c) for c in clips) / (RATE // 2 if half else RATE)
    log(f"{out}: {len(WORDS)} words and {extra} channel clips for {len(seen)} channels, {secs:.1f} s of speech, "
        f"{len(img)} bytes")
    return img


def check(path, log=print):
    img = Path(path).read_bytes()
    magic, ver, words, rate, fmt, n, crc = HDR.unpack_from(img)
    ok = magic == VP_MAGIC and 1 <= ver <= VP_VERSION and fmt == VP_FMT_ULAW and rate in (RATE, RATE // 2)
    data = img[VP_DATA_OFF:VP_DATA_OFF + n]
    good = ok and len(data) == n and (zlib.crc32(data) & 0xFFFFFFFF) == crc
    log(f"{path}: {'good' if good else 'BAD'}, version {ver}, {words} clips, {n} bytes")
    for i in range(min(words, VP_WORDS_MAX)):
        off, ln = struct.unpack_from("<II", img, HDR.size + 8 * i)
        log(f"  {i:3d} {WORDS[i] if i < len(WORDS) else '(channel clip)':<14} {ln / RATE:5.2f} s")
    if good and ver >= 2:
        cnt = struct.unpack_from("<H", img, VP_MAP_OFF)[0]
        for k in range(cnt):
            ch, w = struct.unpack_from("<HH", img, VP_MAP_OFF + 4 + 4 * k)
            log(f"  channel {ch} -> clip {w}")
    return good


def voices():
    """The voices Windows has -> [name]"""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                        ".GetInstalledVoices() | % { $_.VoiceInfo.Name }"], check=True, capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return [v.strip() for v in r.stdout.splitlines() if v.strip()]


def send(port, path, log=print, progress=None):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build" / "upstream" / "tools"))
    import cps_client
    body = Path(path).read_bytes()
    if not check(path, log=lambda *_: None):
        raise ValueError("not sending a bad pack")
    start = VP_ADDR - CPS_OFFSET
    img = bytearray(b"\xff" * (start + len(body)))
    img[start:] = body
    cps = cps_client.open_cps(port, offset=CPS_OFFSET)
    try:
        cps.write_image(img, [(start, start + len(body))], reboot=False,
                        progress=progress or (lambda i, n: print(f"\r{100 * i / n:5.1f}%", end="", flush=True)))
        if progress is None:
            print()
        back = cps.read_image([(start, start + 0x1000)], image=bytearray(len(img)))
        if bytes(back[start:start + 0x1000]) != body[:0x1000]:
            raise ValueError("the header read back differs")
        log("sent; the radio checks it within a few seconds")
    finally:
        cps.close()


RATE_8K = 8000
CPS_OFFSET = 0x700000   # the DM-32's open-firmware image base: image address = flash address - this


def ulaw_encode(x):
    """x: float array in -1..1 -> u-law bytes (G.711)"""
    import numpy as np
    s = np.clip(np.round(x * 32124.0), -32124, 32124).astype(np.int32)
    sign = (s < 0).astype(np.int32)
    m = np.abs(s) + 0x84
    exp = np.zeros_like(m)
    for e in range(7, 0, -1):
        hit = (exp == 0) & (m >= (0x84 << e))
        exp[hit] = e
    mant = (m >> (exp + 3)) & 0x0F
    return (~((sign << 7) | (exp << 4) | mant) & 0xFF).astype(np.uint8).tobytes()


def load_wav(path):
    """A WAV file -> (mono float samples at 8 kHz, its own length in s)"""
    import numpy as np
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width == 1:
        a = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) / 128
    elif width == 2:
        a = np.frombuffer(raw, "<i2").astype(np.float64) / 32768
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16
        a = np.where(v & 0x800000, v - 0x1000000, v).astype(np.float64) / 8388608
    elif width == 4:
        a = np.frombuffer(raw, "<i4").astype(np.float64) / 2147483648
    else:
        raise ValueError(f"{width * 8}-bit samples aren't supported")
    a = a.reshape(-1, ch).mean(axis=1)
    secs = len(a) / rate
    if rate != RATE_8K:
        if rate > RATE_8K:     # a simple low-pass (moving average over the decimation ratio) before resampling
            k = max(1, int(round(rate / RATE_8K)))
            if k > 1:
                a = np.convolve(a, np.ones(k) / k, mode="same")
        t = np.arange(0, len(a) / rate, 1 / RATE_8K)
        a = np.interp(t, np.arange(len(a)) / rate, a)
    a = a - a.mean()
    peak = float(np.max(np.abs(a))) if len(a) else 0.0
    if peak < 1e-4:
        raise ValueError("the recording is silent")
    return a * (0.95 / peak), secs



def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    opt = {}
    pos = []
    i = 0
    while i < len(rest):
        if rest[i] == "--half":
            opt["half"] = True
            i += 1
        elif rest[i] in ("--voice", "--rate", "--library"):
            opt[rest[i][2:]] = rest[i + 1]
            i += 2
        else:
            pos.append(rest[i])
            i += 1
    if cmd == "make":
        make(pos[0] if pos else DEFAULT_OUT, opt.get("voice"), int(opt.get("rate", 1)), opt.get("library"),
             half=opt.get("half") or None)
    elif cmd == "voices":
        print("\n".join(voices()))
    elif cmd == "check":
        sys.exit(0 if check(pos[0] if pos else DEFAULT_OUT) else 1)
    elif cmd == "send":
        send(pos[0], pos[1] if len(pos) > 1 else DEFAULT_OUT)
    else:
        sys.exit(f"unknown command {cmd!r}")


if __name__ == "__main__":
    main(sys.argv[1:])

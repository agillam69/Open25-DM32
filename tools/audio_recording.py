#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
import collections
import datetime
import re
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RATE = 8000


def medium_level_pcm(pcm):
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if not samples.size:
        return pcm
    peak = float(np.abs(samples).max())
    if peak < 32:
        return pcm
    voiced = samples[np.abs(samples) >= max(32, peak * 0.05)]
    rms = float(np.sqrt(np.mean(voiced * voiced)))
    gain = min(4.0, (32768 * 10 ** (-20 / 20)) / rms, (32767 * 10 ** (-1 / 20)) / peak)
    return np.clip(np.rint(samples * gain), -32768, 32767).astype("<i2").tobytes()


def call_metadata(view):
    if str(view.get("p25t.on")) == "1":
        if str(view.get("p25t.state")) != "3" or str(view.get("p25t.enc")) == "1":
            return None
        tg, src = view.get("p25t.tg", 0), view.get("p25t.src", 0)
    elif str(view.get("p25.on")) == "1" and str(view.get("p25.rx")) == "1":
        tg, src = view.get("p25.dst", 0), view.get("p25.src", 0)
    else:
        return None
    if str(view.get("p25.rx")) == "1" and str(view.get("p25.enc")) == "1":
        return None
    return {"channel": view.get("channel_name") or view.get("ch.name") or "P25",
            "tg": str(tg or 0), "src": str(src or 0)}


class CallRecorder:
    def __init__(self, notify):
        self.notify = notify
        self.enabled = False
        self.folder = None
        self.metadata = None
        self.pcm = bytearray()
        self.preroll = collections.deque(maxlen=32)
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio-recording")
        self.pending = []

    def configure(self, enabled, folder):
        self.finish()
        self.enabled = bool(enabled)
        self.folder = Path(folder)
        self.preroll.clear()
        self.notify(f"Recording {'armed' if self.enabled else 'off'}; medium saved level (-20 dBFS speech target)")

    def update_view(self, view):
        metadata = call_metadata(view) if self.enabled else None
        if metadata is None:
            self.finish()
            return
        if self.metadata and (metadata["channel"], metadata["tg"]) != (self.metadata["channel"], self.metadata["tg"]):
            self.finish()
        if self.metadata and self.metadata["src"] not in ("0", metadata["src"]) and metadata["src"] != "0":
            self.finish()
        if self.metadata is None:
            self.metadata = metadata
            self.pcm = bytearray(b"".join(self.preroll))
            self.preroll.clear()
            self.notify(f"Recording {metadata['channel']} / TG {metadata['tg']} (medium saved level)")
        elif metadata["src"] != "0":
            self.metadata["src"] = metadata["src"]

    def feed(self, samples):
        if not self.enabled:
            return
        pcm = samples.astype("<i2", copy=False).tobytes()
        self.preroll.append(pcm)
        if self.metadata is not None:
            self.pcm.extend(pcm)
            if len(self.pcm) >= RATE * 2 * 120:
                self.flush()

    def flush(self):
        if not self.pcm or self.metadata is None:
            return
        self.pending = [future for future in self.pending if not future.done()]
        if len(self.pending) >= 4:
            self.enabled = False
            self.notify("Recording stopped: disk writer backlog is full; this segment could not be saved")
            self.pcm.clear()
            return
        pcm = bytes(self.pcm)
        self.pcm.clear()
        self.pending.append(self.writer.submit(self.save, self.folder, dict(self.metadata), pcm))

    def finish(self):
        if self.metadata is not None:
            self.flush()
            self.metadata = None
            self.preroll.clear()

    def save(self, folder, metadata, pcm):
        def safe(value):
            return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("._")[:48] or "unknown"
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        name = f"{stamp}_{safe(metadata['channel'])}_TG{safe(metadata['tg'])}_SRC{safe(metadata['src'])}_{uuid.uuid4().hex[:8]}.wav"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            pcm = medium_level_pcm(pcm)
            with wave.open(str(folder / name), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(RATE)
                output.writeframes(pcm)
        except (OSError, ValueError, wave.Error) as error:
            self.notify(f"Recording save failed: {error}")
        else:
            self.notify(f"Saved recording: {folder / name}")

    def close(self, wait=False):
        self.finish()
        self.writer.shutdown(wait=wait)

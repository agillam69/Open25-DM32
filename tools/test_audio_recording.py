#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock

from audio_recording import CallRecorder, call_metadata, medium_level_pcm

try:
    import numpy as np
except ImportError:
    np = None


class CallMetadataTests(unittest.TestCase):
    def test_control_channel_is_not_a_voice_recording(self):
        self.assertIsNone(call_metadata({"p25t.on": "1", "p25t.state": "2"}))

    def test_encrypted_call_is_not_recorded(self):
        self.assertIsNone(call_metadata({"p25t.on": "1", "p25t.state": "3", "p25t.enc": "1"}))
        self.assertIsNone(call_metadata({"p25.on": "1", "p25.rx": "1", "p25.enc": "1"}))

    def test_trunk_metadata_does_not_reuse_stale_voice_identity(self):
        metadata = call_metadata({"p25t.on": "1", "p25t.state": "3", "p25t.tg": "10001",
                                  "p25t.src": "123", "p25.dst": "999", "p25.src": "888"})
        self.assertEqual((metadata["tg"], metadata["src"]), ("10001", "123"))


@unittest.skipIf(np is None, "numpy is required for WAV normalization tests")
class AudioRecordingTests(unittest.TestCase):
    def active(self, tg="10001", src="123"):
        return {"p25t.on": "1", "p25t.state": "3", "p25t.enc": "0", "p25t.tg": tg,
                "p25t.src": src, "channel_name": "FRV Northern"}

    def test_medium_level_is_consistent_for_quiet_and_loud_speech(self):
        for amplitude in (1000, 20000, -32768):
            pcm = np.full(160, amplitude, dtype="<i2").tobytes()
            saved = np.frombuffer(medium_level_pcm(pcm), dtype="<i2").astype(float)
            self.assertAlmostEqual(float(np.abs(saved).mean()), 3276.8, delta=1)
            self.assertLessEqual(float(np.abs(saved).max()), 29205)

    def test_silence_is_not_amplified(self):
        pcm = bytes(320)
        self.assertEqual(medium_level_pcm(pcm), pcm)
        self.assertEqual(medium_level_pcm(b""), b"")

    def test_recording_is_off_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = CallRecorder(Mock())
            recorder.feed(np.ones(160, dtype=np.int16))
            recorder.update_view(self.active())
            recorder.close(wait=True)
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertIsNone(recorder.metadata)

    def test_complete_call_is_saved_as_medium_level_mono_wav_with_preroll(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = CallRecorder(Mock())
            recorder.configure(True, folder)
            recorder.feed(np.full(160, 1000, dtype=np.int16))
            recorder.update_view(self.active())
            recorder.feed(np.full(160, 1000, dtype=np.int16))
            recorder.update_view({"p25t.on": "1", "p25t.state": "2"})
            recorder.close(wait=True)
            files = list(Path(folder).glob("*.wav"))
            self.assertEqual(len(files), 1)
            self.assertIn("TG10001_SRC123", files[0].name)
            with wave.open(str(files[0]), "rb") as recording:
                self.assertEqual((recording.getnchannels(), recording.getsampwidth(), recording.getframerate()),
                                 (1, 2, 8000))
                self.assertEqual(recording.getnframes(), 320)
                saved = np.frombuffer(recording.readframes(320), dtype="<i2")
                self.assertTrue(np.all(saved == 3277))

    def test_disabling_recording_finishes_current_file(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = CallRecorder(Mock())
            recorder.configure(True, folder)
            recorder.update_view(self.active())
            recorder.feed(np.full(160, 1000, dtype=np.int16))
            recorder.configure(False, folder)
            recorder.feed(np.full(160, 1000, dtype=np.int16))
            recorder.close(wait=True)
            files = list(Path(folder).glob("*.wav"))
            self.assertEqual(len(files), 1)
            with wave.open(str(files[0]), "rb") as recording:
                self.assertEqual(recording.getnframes(), 160)

    def test_new_talkgroup_creates_separate_file_without_previous_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = CallRecorder(Mock())
            recorder.configure(True, folder)
            recorder.update_view(self.active())
            recorder.feed(np.full(160, 1000, dtype=np.int16))
            recorder.update_view(self.active(tg="10002"))
            recorder.feed(np.full(160, 2000, dtype=np.int16))
            recorder.close(wait=True)
            files = list(Path(folder).glob("*.wav"))
            self.assertEqual(len(files), 2)
            for path in files:
                with wave.open(str(path), "rb") as recording:
                    self.assertEqual(recording.getnframes(), 160)

    def test_file_errors_are_reported_without_interrupting_playback(self):
        with tempfile.TemporaryDirectory() as folder:
            blocker = Path(folder) / "file"
            blocker.write_bytes(b"not a directory")
            notify = Mock()
            recorder = CallRecorder(notify)
            recorder.configure(True, blocker)
            recorder.update_view(self.active())
            recorder.feed(np.ones(160, dtype=np.int16))
            recorder.close(wait=True)
            self.assertTrue(any("save failed" in call.args[0] for call in notify.call_args_list))

    def test_file_names_cannot_escape_recording_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = CallRecorder(Mock())
            recorder.configure(True, folder)
            metadata = self.active()
            metadata["channel_name"] = "../../other\\name"
            recorder.update_view(metadata)
            recorder.feed(np.ones(160, dtype=np.int16))
            recorder.close(wait=True)
            files = list(Path(folder).glob("*.wav"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].parent, Path(folder))


if __name__ == "__main__":
    unittest.main()

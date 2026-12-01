#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
import struct
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from radio_console import Console, Link, Player, encryption_details, fit_screen_zoom, listening_profiles

try:
    import numpy as np
except ImportError:
    np = None


class AudioSchedulingTests(unittest.TestCase):
    def make_link(self, tap):
        link = Link.__new__(Link)
        link.tap = tap
        link.dl = Mock()
        link.dl.view.side_effect = [{"core": "ok"}, {"channel": "ok"},
                                    {"p25": "ok"}, {"p25_trunk": "ok"}]
        link.read_audio = Mock(side_effect=lambda expect: expect + 1)
        return link

    def test_status_reads_service_audio_between_sections(self):
        link = self.make_link(True)
        order = Mock()
        order.attach_mock(link.dl.view, "view")
        order.attach_mock(link.read_audio, "audio")
        expect, view = link.read_view(10)
        self.assertEqual(expect, 14)
        self.assertEqual(view, {"core": "ok", "channel": "ok", "p25": "ok", "p25_trunk": "ok"})
        self.assertEqual([c[0] for c in order.mock_calls], ["view", "audio"] * 4)
        self.assertEqual([c.args[0] for c in link.read_audio.call_args_list], [10, 11, 12, 13])

    def test_initial_screen_is_captured_before_audio_starts(self):
        link = self.make_link(True)
        link.rd = Mock()
        link.player = Mock()
        link.log = None
        link.rd.to_rgb.return_value = (1, 1, [b"rgb"])
        link.dl.screenshot.return_value = ({}, b"screen", True)
        link.frames = Mock()
        link.status = Mock()
        link.stop = Mock()
        link.stop.is_set.return_value = True
        link.mot_enable = Mock()
        order = Mock()
        order.attach_mock(link.dl.screenshot, "screenshot")
        order.attach_mock(link.dl.request, "request")
        link.loop()
        link.frames.put.assert_called_once_with((1, 1, b"rgb"))
        self.assertEqual([c[0] for c in order.mock_calls], ["screenshot", "request", "request"])

    def test_status_reads_without_speaker_tap(self):
        link = self.make_link(False)
        expect, view = link.read_view(None)
        self.assertIsNone(expect)
        self.assertEqual(len(view), 4)
        link.read_audio.assert_not_called()


@unittest.skipIf(np is None, "numpy is required for audio decoding tests")
class ScreenActivityTests(unittest.TestCase):
    def read_block(self, predictor):
        link = Link.__new__(Link)
        link.np = np
        link.player = Mock()
        link.audio_at = 10.0
        link.recorder = Mock()
        link.reset_audio_stats()
        link.dl = Mock()
        block = struct.pack("<IhB", 0, predictor, 0) + bytes(80)
        link.dl.request.return_value = (0, struct.pack("<IIB", 1, 0, 1) + block)
        with patch("radio_console.time.monotonic", return_value=100.0):
            self.assertEqual(link.read_audio(None), 1)
        link.player.push.assert_called_once()
        return link

    def test_silent_samples_do_not_keep_screen_paused(self):
        self.assertEqual(self.read_block(0).audio_at, 10.0)

    def test_voice_samples_postpone_screen_refresh(self):
        self.assertEqual(self.read_block(1000).audio_at, 100.0)

    def test_negative_voice_samples_postpone_screen_refresh(self):
        self.assertEqual(self.read_block(-1000).audio_at, 100.0)


class EncryptionInfoTests(unittest.TestCase):
    def test_unknown_metadata_is_not_reported_as_clear(self):
        self.assertIn("not reported", encryption_details({}))

    def test_current_encrypted_call(self):
        text = encryption_details({"p25.on": "1", "p25.rx": "1", "p25.enc": "1",
                                   "p25.dst": "30584", "p25.src": "12345"})
        self.assertIn("Current voice: encrypted", text)
        self.assertIn("TG 30584", text)
        self.assertIn("source 12345", text)
        self.assertIn("No decryption", text)

    def test_idle_encryption_flag_is_explicitly_historical(self):
        text = encryption_details({"p25.on": "1", "p25.rx": "0", "p25.enc": "1"})
        self.assertIn("Last voice: encrypted", text)
        self.assertNotIn("Current voice", text)

    def test_stopped_engines_do_not_show_stale_metadata(self):
        text = encryption_details({"p25.on": "0", "p25.enc": "1", "p25.dst": "123",
                                   "p25t.on": "0", "p25t.refused": "1", "p25t.refused_tg": "456"})
        self.assertNotIn("123", text)
        self.assertNotIn("456", text)

    def test_refused_grant_has_no_unrelated_source(self):
        text = encryption_details({"p25t.on": "1", "p25t.refused": "1", "p25t.refused_tg": "30584",
                                   "p25t.src": "999", "p25.src": "888", "p25t.enc_skip": "7"})
        self.assertIn("Last encrypted refusal: TG 30584", text)
        self.assertIn("Encrypted grants skipped: 7", text)
        self.assertNotIn("999", text)
        self.assertNotIn("888", text)

    def test_unit_call_is_not_labeled_as_talkgroup(self):
        text = encryption_details({"p25.on": 1, "p25.enc": 1, "p25.unit": 1, "p25.dst": 42})
        self.assertIn("unit 42", text)
        self.assertNotIn("TG 42", text)

    def test_display_can_be_disabled_without_formatting_metadata(self):
        console = Console.__new__(Console)
        console.show_encrypted_info = Mock()
        console.show_encrypted_info.get.return_value = False
        console.encryptionl = Mock()
        with patch("radio_console.encryption_details") as details:
            console.update_encryption_info()
        details.assert_not_called()
        console.encryptionl.grid_remove.assert_called_once()

    def test_display_can_be_enabled_without_radio_commands(self):
        console = Console.__new__(Console)
        console.show_encrypted_info = Mock()
        console.show_encrypted_info.get.return_value = True
        console.last_view = {}
        console.encryptionl = Mock()
        console.update_encryption_info()
        console.encryptionl.grid.assert_called_once()
        self.assertIn("not reported", console.encryptionl.configure.call_args.kwargs["text"])


@unittest.skipIf(np is None, "numpy is required for audio diagnostics tests")
class AudioDiagnosticsTests(unittest.TestCase):
    def make_link(self, sequences):
        link = Link.__new__(Link)
        link.np, link.player, link.dl = np, Mock(), Mock()
        link.recorder = Mock()
        link.reset_audio_stats()
        link.dl.request.side_effect = [(0, struct.pack("<IIB", 100, 7, 1) +
                                       struct.pack("<IhB", seq, 0, 0) + bytes(80)) for seq in sequences]
        return link

    def test_transport_counts_missing_blocks_and_reports_firmware_drops(self):
        link = self.make_link([0, 3])
        expect = link.read_audio(None)
        self.assertEqual(link.read_audio(expect), 4)
        self.assertEqual(link.audio_stats["tap_received_blocks"], 2)
        self.assertEqual(link.audio_stats["tap_missing_blocks"], 2)
        self.assertEqual(link.audio_stats["tap_dropped_blocks"], 7)
        self.assertEqual(len(link.player.push.call_args_list[1].args[0]), 320)

    def test_sequence_wrap_is_not_a_gap(self):
        link = self.make_link([0xFFFFFFFF, 0])
        self.assertEqual(link.read_audio(link.read_audio(0xFFFFFFFF)), 1)
        self.assertEqual(link.audio_stats["tap_missing_blocks"], 0)
        self.assertEqual(link.audio_stats["tap_sequence_resyncs"], 0)

    def test_backward_sequence_is_a_resync_not_billions_of_missing_blocks(self):
        link = self.make_link([0])
        link.read_audio(100)
        self.assertEqual(link.audio_stats["tap_missing_blocks"], 0)
        self.assertEqual(link.audio_stats["tap_sequence_resyncs"], 1)

    def test_read_time_and_poll_gap_are_measured_separately(self):
        link = self.make_link([0, 1])
        with patch("radio_console.time.monotonic", side_effect=[0.0, 0.02, 0.1, 0.13]):
            link.read_audio(link.read_audio(None))
        self.assertEqual(link.audio_stats["tap_max_read_ms"], 30)
        self.assertEqual(link.audio_stats["tap_max_poll_gap_ms"], 110)

    def test_idle_silence_does_not_repeatedly_count_buffer_starvation(self):
        player = Player(Mock(), np, prefill_ms=20)
        out = np.empty((320, 1), dtype=np.int16)
        status = SimpleNamespace(output_underflow=False)
        player.push(np.ones(160, dtype=np.int16))
        player._cb(out, 320, None, status)
        player._cb(out, 320, None, status)
        self.assertEqual(player.stats()["pc_buffer_runs_dry"], 1)
        self.assertEqual(player.stats()["pc_queue_ms"], 0)
        self.assertEqual(player.stats()["pc_output_underflows"], 0)
        player._cb(out, 320, None, SimpleNamespace(output_underflow=True))
        self.assertEqual(player.stats()["pc_output_underflows"], 1)
        player.close()

    def test_backlog_discard_counter_matches_actual_removed_samples(self):
        player = Player(Mock(), np)
        for _ in range(51):
            player.push(np.zeros(160, dtype=np.int16))
        self.assertEqual(player.stats()["pc_discarded_samples"], 6880)
        self.assertEqual(player.stats()["pc_queue_ms"], 160)
        player.close()


class SpeakerTapStartupTests(unittest.TestCase):
    def make_link(self):
        class DebugError(Exception):
            def __init__(self, message, status=None):
                super().__init__(message)
                self.status = status
        link = Link.__new__(Link)
        link.rd = SimpleNamespace(DebugLinkError=DebugError)
        link.player, link.dl, link.say, link.log = Mock(), Mock(), Mock(), Mock()
        return link

    def test_timeout_is_retried_not_mislabeled_as_missing_firmware(self):
        link = self.make_link()
        link.dl.request.side_effect = link.rd.DebugLinkError("timeout")
        with self.assertRaises(link.rd.DebugLinkError):
            link.start_audio()
        self.assertTrue(link.tap)
        self.assertIn("timeout", link.say.call_args.kwargs["audio"])
        self.assertIn("reconnecting", link.say.call_args.kwargs["audio"])
        self.assertNotIn("no speaker tap", link.say.call_args.kwargs["audio"])

    def test_only_unknown_command_disables_audio_for_connection(self):
        link = self.make_link()
        link.dl.request.side_effect = link.rd.DebugLinkError("unknown command", 1)
        link.start_audio()
        self.assertFalse(link.tap)
        self.assertIn("unknown speaker-tap command", link.say.call_args.kwargs["audio"])
        link.dl.request.side_effect = None
        link.start_audio()
        self.assertTrue(link.tap)
        self.assertEqual(link.say.call_args.kwargs["audio"], "speaker tap on")

    def test_busy_error_does_not_permanently_disable_audio(self):
        link = self.make_link()
        link.dl.request.side_effect = link.rd.DebugLinkError("busy", 3)
        with self.assertRaises(link.rd.DebugLinkError):
            link.start_audio()
        self.assertTrue(link.tap)

    def test_no_player_does_not_request_audio(self):
        link = self.make_link()
        link.player = None
        link.start_audio()
        self.assertFalse(link.tap)
        link.dl.request.assert_not_called()


class ScreenCaptureTests(unittest.TestCase):
    def make_link(self):
        link = Link.__new__(Link)
        link.rd = SimpleNamespace(DebugLinkError=RuntimeError, to_rgb=Mock(return_value=(1, 1, [b"rgb"])))
        link.dl, link.frames, link.say, link.log = Mock(), Mock(), Mock(), Mock()
        link.dl.screenshot.return_value = ({}, b"screen", True)
        return link

    def test_stable_complete_frame_is_published(self):
        link = self.make_link()
        self.assertTrue(link.capture_screen())
        link.frames.put.assert_called_once_with((1, 1, b"rgb"))
        link.dl.screenshot.assert_called_once_with(tries=1)

    def test_unstable_frame_does_not_replace_previous_image(self):
        link = self.make_link()
        link.dl.screenshot.return_value = ({}, b"partial", False)
        self.assertFalse(link.capture_screen())
        link.frames.put.assert_not_called()
        link.rd.to_rgb.assert_not_called()

    def test_failed_refresh_does_not_disconnect_audio(self):
        link = self.make_link()
        link.dl.screenshot.side_effect = RuntimeError("screen changed")
        self.assertFalse(link.capture_screen())
        link.frames.put.assert_not_called()
        self.assertIn("retaining the last image", link.say.call_args.kwargs["screen"])
        self.assertNotIn("link", link.say.call_args.kwargs)

    def test_incomplete_pixels_are_not_published(self):
        link = self.make_link()
        link.rd.to_rgb.return_value = (2, 2, [b"rgb"])
        self.assertFalse(link.capture_screen())
        link.frames.put.assert_not_called()

    def test_bad_frame_does_not_clear_the_display(self):
        console = Console.__new__(Console)
        console.photo = previous = object()
        console.screen, console.screen_status = Mock(), Mock()
        console.draw_screen(2, 2, b"rgb")
        self.assertIs(console.photo, previous)
        console.screen.configure.assert_not_called()

    def test_fit_preserves_aspect_and_caps_zoom(self):
        self.assertEqual(fit_screen_zoom(220, 310, 400, 500), (3, 2))
        self.assertEqual(fit_screen_zoom(220, 310, 110, 155), (1, 2))
        self.assertEqual(fit_screen_zoom(220, 310, 2000, 2000), (2, 1))


class WindowSizingTests(unittest.TestCase):
    def test_content_remains_scrollable_when_wider_than_viewport(self):
        console = Console.__new__(Console)
        console.viewport = Mock()
        console.content = Mock()
        console.content.winfo_reqwidth.return_value = 1000
        console.content_window = 1
        console.resize_content(SimpleNamespace(width=600))
        console.viewport.itemconfigure.assert_called_once_with(1, width=1000)

    def test_content_expands_to_fill_wider_window(self):
        console = Console.__new__(Console)
        console.viewport = Mock()
        console.content = Mock()
        console.content.winfo_reqwidth.return_value = 600
        console.content_window = 1
        console.resize_content(SimpleNamespace(width=1200))
        console.viewport.itemconfigure.assert_called_once_with(1, width=1200)


class ListeningProfileTests(unittest.TestCase):
    def make_codeplug(self):
        channel = SimpleNamespace(n=72, kind=3, rx_only=True, system=1, contact=0, rx_list=0,
                                  name="MMR ALL", follow_all=True, live_tag=lambda: bytes([3, 1, 0, 0, 0]))
        cp = Mock()
        cp.channels.return_value = [channel]
        cp.zones.return_value = [(7, "MMR", [999, 72])]
        cp.contacts.return_value = {}
        cp.systems = {1: SimpleNamespace(type=3, flags=0, name="MMR")}
        return cp, channel

    def test_profiles_use_active_zone_index_and_compact_member_position(self):
        cp, _ = self.make_codeplug()
        profile, = listening_profiles(cp)
        self.assertEqual((profile["zone_index"], profile["position"], profile["number"]), (0, 0, 72))
        self.assertEqual(profile["target"], "Follow all")

    def test_transmit_enabled_profiles_are_excluded(self):
        cp, channel = self.make_codeplug()
        channel.rx_only = False
        self.assertEqual(listening_profiles(cp), [])
        channel.rx_only = True
        cp.systems[1].flags = 2
        self.assertEqual(listening_profiles(cp), [])
        cp.systems[1].flags = 0
        channel.live_tag = lambda: bytes([3, 1, 0, 0, 1])
        self.assertEqual(listening_profiles(cp), [])

    def test_selected_group_and_rx_list_are_not_presented_as_single_group_hold(self):
        cp, channel = self.make_codeplug()
        channel.follow_all, channel.contact, channel.rx_list = False, 1, 4
        cp.contacts.return_value = {1: ("FRV Northern", 10001, 0)}
        self.assertEqual(listening_profiles(cp)[0]["target"], "TG 10001 + RX list 4")

    def test_selection_uses_channel_controls_not_manual_voice_frequency(self):
        cp, _ = self.make_codeplug()
        profile, = listening_profiles(cp)
        link = Link.__new__(Link)
        link.dl = Mock()
        link.dl.view.return_value = {"codeplug": "open-firmware", "zone_count": "1"}
        link.say = Mock()
        link.command("profile", profile)
        self.assertEqual([call[0] for call in link.dl.mock_calls], ["view", "vfo", "zone", "zone_pos"])
        link.dl.vfo.assert_called_once_with(False)
        link.dl.zone.assert_called_once_with(0)
        link.dl.zone_pos.assert_called_once_with(0)
        self.assertIsNone(link.scan)

    def test_obviously_mismatched_snapshot_does_not_change_channels(self):
        cp, _ = self.make_codeplug()
        link = Link.__new__(Link)
        link.dl = Mock()
        link.dl.view.return_value = {"codeplug": "open-firmware", "zone_count": "2"}
        link.say = Mock()
        link.command("profile", listening_profiles(cp)[0])
        link.dl.zone.assert_not_called()
        link.dl.vfo.assert_not_called()
        self.assertIn("refused", link.say.call_args.kwargs["listening"])


if __name__ == "__main__":
    unittest.main()

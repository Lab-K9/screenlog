import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from screenlog.logger import create_log_entry, read_log_entries, write_log_entry
from screenlog.frames import SavedFrame
from screenlog.ocr import OCRResult
from screenlog.privacy import Decision, WindowTarget
from screenlog.recorder import CaptureRecorder, should_flush_entry


NOW = datetime.fromisoformat("2026-06-17T10:00:00+09:00")
TARGET = WindowTarget("org.example.synthetic", 3, 7, "Synthetic title")


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.guard = Mock(return_value=Decision("ready", TARGET))
        self.frame = Mock(return_value=bytes(1024))
        self.ocr = Mock(return_value=OCRResult("example OCR", 0.9))
        self.save = Mock(side_effect=lambda image, stamp: SavedFrame("test.jpg", bytes(image)))
        self.recorder = CaptureRecorder(
            guard=self.guard, frame=self.frame, thumbnail=lambda frame: frame,
            ocr=self.ocr, save=self.save,
        )

    def test_should_flush_entry_after_interval(self):
        entry = create_log_entry("Synthetic", "Test", "", timestamp=NOW)
        self.assertFalse(should_flush_entry(entry, NOW + timedelta(seconds=299), flush_interval_seconds=300))
        self.assertTrue(should_flush_entry(entry, NOW + timedelta(seconds=300), flush_interval_seconds=300))

    def test_unchanged_rotation_retains_frame_without_overlap(self):
        first = self.recorder.sample(None, timestamp=NOW).current_entry
        second = self.recorder.sample(first, timestamp=NOW + timedelta(minutes=5))

        self.assertIs(second.to_write, first)
        self.assertEqual(second.current_entry["snapshot_count"], 1)
        self.assertEqual(second.reason, "unchanged")
        self.assertEqual(second.current_entry["frame_id"], first["frame_id"])
        self.assertNotEqual(second.current_entry["segment_id"], first["segment_id"])
        self.save.assert_called_once()
        self.ocr.assert_called_once()

    def test_empty_ocr_is_distinct_from_ocr_failure(self):
        self.ocr.return_value = OCRResult("", None)
        result = self.recorder.sample(None, timestamp=NOW)
        self.assertEqual(result.current_entry["capture_status"], "empty_ocr")
        self.assertTrue(result.current_entry["is_suspicious"])
        self.ocr.side_effect = RuntimeError("synthetic private value")
        self.frame.return_value = bytes([255]) * 1024
        failure = self.recorder.sample(result.current_entry, timestamp=NOW + timedelta(seconds=10))
        self.assertEqual(failure.reason, "ocr_failed")
        self.assertNotIn("synthetic private value", str(failure.current_entry))

    def test_excluded_cycles_omit_titles_and_never_grab_frame(self):
        for status in (
            "locked_or_asleep", "authentication", "app_excluded", "target_unknown",
            "screen_permission_denied", "accessibility_denied", "idle", "paused",
        ):
            with self.subTest(status=status):
                self.guard.return_value = Decision(status)
                result = self.recorder.sample(None, timestamp=NOW)
                self.assertEqual(result.reason, status)
                entry = result.current_entry
                self.assertEqual(entry["ocr_text"], "")
                self.assertEqual(entry["window_title"], "Unknown")
                self.assertNotIn("working_bundle_id", entry)
                self.assertNotIn("top_windows", entry)
                self.assertNotIn("image_path", entry)
                self.assertEqual(entry.get("idle", False), status == "idle")
        self.frame.assert_not_called()
        self.ocr.assert_not_called()
        self.save.assert_not_called()

    def test_idle_segments_continue_and_rotation_to_active_flushes_idle(self):
        self.guard.return_value = Decision("idle")
        idle = self.recorder.sample(None, timestamp=NOW)
        continued = self.recorder.sample(idle.current_entry, timestamp=NOW + timedelta(seconds=10))
        self.assertEqual(continued.current_entry["snapshot_count"], 2)
        self.assertEqual(continued.current_entry["end_time"], (NOW + timedelta(seconds=10)).astimezone().isoformat())
        self.guard.return_value = Decision("ready", TARGET)
        active = self.recorder.sample(continued.current_entry, timestamp=NOW + timedelta(seconds=20))
        self.assertIs(active.to_write, continued.current_entry)
        self.assertNotIn("idle", active.current_entry)

    def test_target_change_during_frame_or_ocr_never_persists(self):
        ready = Decision("ready", TARGET)
        excluded = Decision("authentication")
        self.guard.side_effect = [ready, excluded, ready, ready, excluded]
        first = self.recorder.sample(None, timestamp=NOW)
        self.ocr.assert_not_called()
        second = self.recorder.sample(first.current_entry, timestamp=NOW + timedelta(seconds=10))
        self.ocr.assert_called_once()
        self.save.assert_not_called()
        self.assertEqual(first.reason, "authentication")
        self.assertEqual(second.reason, "authentication")
        self.assertNotIn(TARGET.title, str(second.current_entry))

    def test_large_visual_change_and_window_switch_are_independent_triggers(self):
        first = self.recorder.sample(None, timestamp=NOW)
        self.frame.return_value = bytes([40]) * 1024
        second = self.recorder.sample(first.current_entry, timestamp=NOW + timedelta(seconds=10))
        self.guard.return_value = Decision("ready", WindowTarget(TARGET.bundle_id, TARGET.pid, 8, TARGET.title))
        third = self.recorder.sample(second.current_entry, timestamp=NOW + timedelta(seconds=20))
        self.assertEqual(second.reason, "captured")
        self.assertEqual(third.reason, "captured")
        self.assertEqual(len({x.current_entry["frame_id"] for x in (first, second, third)}), 3)
        self.assertEqual(self.save.call_count, 3)

    def test_write_log_entry_keeps_empty_ocr_diagnostics(self):
        with TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "2026-06-17.jsonl"
            self.ocr.return_value = OCRResult("", None)
            result = self.recorder.sample(None, timestamp=NOW)
            self.assertTrue(write_log_entry(result.current_entry, log_file=log_path))
            entries = read_log_entries(log_file=log_path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["capture_status"], "empty_ocr")

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from screenlog.frames import SavedFrame
from screenlog.ocr import OCRResult
from screenlog.recorder import CaptureRecorder
from screenlog.privacy import Decision, WindowTarget


NOW = datetime(2026, 12, 18, 1, tzinfo=timezone.utc)
TARGET = WindowTarget("org.example.synthetic", 42, 13, "Test window")


class ActivityTests(unittest.TestCase):
    def test_unchanged_probe_keeps_duration_without_running_ocr_or_saving(self):
        ocr = Mock(return_value=OCRResult("synthetic", 0.9))
        save = Mock(return_value=SavedFrame("synthetic.jpg", bytes(1024)))
        probe = Mock(return_value=bytes(1024))
        full_frame = Mock(return_value="full synthetic frame")
        recorder = CaptureRecorder(
            guard=lambda: Decision("ready", TARGET),
            frame=full_frame,
            probe=probe,
            thumbnail=lambda frame: frame,
            ocr=ocr,
            save=save,
        )
        first = recorder.sample(None, timestamp=NOW)
        later = recorder.sample(first.current_entry, timestamp=NOW + timedelta(seconds=10))
        self.assertEqual(later.reason, "unchanged")
        self.assertEqual(later.current_entry["snapshot_count"], 2)
        self.assertEqual(later.current_entry["image_path"], "synthetic.jpg")
        self.assertEqual(probe.call_count, 2)
        full_frame.assert_called_once_with(TARGET)
        ocr.assert_called_once_with("full synthetic frame")
        save.assert_called_once()


class TimelineTests(unittest.TestCase):
    def test_tick_gap_exclusion_and_frame_ids_are_written_without_leaking_blocked_content(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from screenlog.activity import ActivityService, Timeline
        from screenlog.runtime import load_runtime_settings

        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "events"
            timeline = Timeline(directory)
            activity = ActivityService(load_runtime_settings({}), timeline=timeline)
            guard = Mock(return_value=Decision("ready", TARGET))
            activity._recorder = CaptureRecorder(
                guard=guard, frame=lambda target: bytes(1024),
                thumbnail=lambda frame: frame,
                ocr=lambda frame: OCRResult("synthetic OCR", 0.8),
                save=lambda frame, stamp: SavedFrame("test.jpg", bytes(frame)),
            )
            first = activity.sample(None, NOW)
            second = activity.sample(first.current_entry, NOW + timedelta(seconds=10))
            guard.return_value = Decision("authentication")
            third = activity.sample(second.current_entry, NOW + timedelta(seconds=45))
            events_path = directory / f"{NOW.astimezone():%Y-%m-%d}.jsonl"
            events = [json.loads(line) for line in events_path.read_text().splitlines()]

            self.assertEqual([event["status"] for event in events], [
                "captured", "unchanged", "missed_probes", "authentication",
            ])
            self.assertEqual(events[0]["frame_id"], events[1]["frame_id"])
            self.assertEqual(events[0]["segment_id"], second.current_entry["segment_id"])
            self.assertEqual(events[0]["ocr_text"], "synthetic OCR")
            self.assertNotIn("ocr_text", events[1])
            self.assertNotIn("window_title", events[3])
            self.assertNotIn("bundle_id", events[3])
            self.assertIs(third.to_write, second.current_entry)
            self.assertEqual([event["sequence"] for event in events], [1, 2, 3, 4])
            self.assertEqual(len({event["event_id"] for event in events}), 4)
            self.assertEqual(len({event["session_id"] for event in events}), 1)
            self.assertEqual(events_path.stat().st_mode & 0o777, 0o600)

    def test_operation_opt_in_is_strict_and_pause_drops_events(self):
        from unittest.mock import patch
        from screenlog.activity import ActivityService
        from screenlog.runtime import load_runtime_settings

        timeline = Mock()
        with patch("screenlog.activity.InteractionTap") as tap:
            settings = load_runtime_settings({"interaction_events": "true"})
            activity = ActivityService(settings, timeline=timeline)
            tap.assert_not_called()
            settings = load_runtime_settings({"interaction_events": True, "allowed_bundle_ids": ["org.example.synthetic"]})
            activity = ActivityService(settings, timeline=timeline)
            tap.return_value.start.assert_called_once()

        activity.set_paused(True)
        activity._interaction(NOW, "click", "primary", TARGET)
        activity.set_paused(False)
        activity._interaction(NOW, "click", "primary", TARGET)
        event_calls = [call for call in timeline.emit.call_args_list if call.args[0] == "interaction"]
        self.assertEqual(len(event_calls), 1)
        payload = event_calls[0].kwargs
        self.assertEqual(set(payload), {"operation", "button", "bundle_id", "window_id", "pid"})
        self.assertEqual(payload["bundle_id"], TARGET.bundle_id)

    def test_event_retention_deletes_only_expired_daily_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from screenlog.activity import ActivityService, Timeline
        from screenlog.runtime import load_runtime_settings

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            expired = directory / "2000-01-01.jsonl"
            current = directory / f"{datetime.now():%Y-%m-%d}.jsonl"
            other = directory / "notes.jsonl"
            for file in (expired, current, other):
                file.touch()
            activity = ActivityService(load_runtime_settings({}), timeline=Timeline(directory))
            self.assertEqual(activity.cleanup(30), 1)
            self.assertTrue(current.exists())
            self.assertTrue(other.exists())
            self.assertFalse(expired.exists())

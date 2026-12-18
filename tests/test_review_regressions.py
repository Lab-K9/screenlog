"""Synthetic regressions for PR #22 privacy and deduplication review."""

import json
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screenlog import doctor
from screenlog.activity import ActivityService, Timeline
from screenlog.ocr import OCRResult
from screenlog.privacy import Decision, WindowTarget
from screenlog.recorder import CaptureRecorder
from screenlog.runtime import load_runtime_settings


ORCA = "com.stablyai.orca"
TITLE = "Synthetic workspace"
PRIVATE = "Synthetic excluded second-display title"
NOW = datetime(2026, 12, 18, 12).astimezone()
SETTINGS = {"allowed_bundle_ids": [ORCA], "interaction_events": False, "file_roots": []}


class SyntheticSavedImage(str):
    """Fake save that works with both path-only and path-plus-signature APIs."""

    def __new__(cls, path, signature):
        result = super().__new__(cls, path)
        result.path = path
        result.signature = signature
        result.probe_signature = signature
        return result


class SyntheticWindows:
    def __init__(self, stack):
        self.attrs = {
            ("app", "AXFocusedWindow"): "window",
            ("app", "AXFocusedUIElement"): "window",
            ("window", "AXTitle"): TITLE,
            ("window", "AXRole"): "AXWindow",
            ("window", "AXChildren"): ["text"],
            ("text", "AXRole"): "AXStaticText",
        }
        self.ax = SimpleNamespace(
            kAXErrorSuccess=0, kAXErrorNoValue=-1, kAXErrorAttributeUnsupported=-2,
            AXIsProcessTrusted=Mock(return_value=True), AXUIElementCreateApplication=lambda pid: "app",
            AXUIElementSetMessagingTimeout=Mock(),
            AXUIElementCopyAttributeValue=Mock(side_effect=self.get_attribute),
        )
        self.other_window = {"pid": 102, "id": 22, "title": PRIVATE, "owner": "Synthetic other",
                             "layer": 0, "alpha": 1, "bounds": {"X": 1800}}
        self.orca_window = {"pid": 101, "id": 21, "title": TITLE, "owner": "Orca",
                            "layer": 0, "alpha": 1, "bounds": {"X": 0}}
        self.quartz = SimpleNamespace(
            kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=2,
            kCGNullWindowID=0, kCGWindowOwnerName="owner", kCGWindowOwnerPID="pid",
            kCGWindowLayer="layer", kCGWindowAlpha="alpha", kCGWindowNumber="id", kCGWindowName="title",
            CGWindowListCopyWindowInfo=Mock(return_value=[self.other_window, self.orca_window]),
        )
        self.orca_front = {"focused_bundle_id": ORCA, "focused_pid": 101, "focused_app": "Orca"}
        self.other_front = {"focused_bundle_id": "org.example.other", "focused_pid": 102, "focused_app": PRIVATE}
        stack.enter_context(patch.dict(
            "sys.modules", Quartz=self.quartz, ApplicationServices=self.ax,
            objc=SimpleNamespace(autorelease_pool=nullcontext),
        ))
        stack.enter_context(patch("screenlog.privacy.session_status", return_value="ready"))
        self.front = stack.enter_context(patch("screenlog.privacy.get_focused_app_context", return_value=self.orca_front))
        self.permission = stack.enter_context(patch("screenlog.privacy.screen_recording_preflight", return_value=True))

    def get_attribute(self, element, attribute, out):
        key = element, attribute
        if key in self.attrs:
            return 0, self.attrs[key]
        return -2, None


class ReviewRegressions(unittest.TestCase):
    def test_focused_window_without_ax_children_is_blocked_before_capture(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            windows = SyntheticWindows(stack)
            del windows.attrs["window", "AXChildren"]
            service = ActivityService(load_runtime_settings(SETTINGS), timeline=Timeline(Path(tmp)))
            root = service._recorder
            root.probe = Mock(return_value=bytes(64))
            root.frame = Mock(return_value=bytes(64))
            root.thumbnail = bytes
            root.ocr = Mock(return_value=OCRResult("synthetic text", 0.9))
            root.save = Mock(return_value=SyntheticSavedImage("synthetic.jpg", bytes(1024)))
            result = service.sample(None, NOW)
            self.assertEqual(result.reason, "ax_children_unavailable")
            self.assertNotIn("image_path", result.current_entry)
            self.assertNotEqual(result.current_entry["window_title"], TITLE)
            root.probe.assert_not_called()
            root.frame.assert_not_called()
            root.ocr.assert_not_called()
            root.save.assert_not_called()

    def test_inconclusive_ocr_does_not_persist_any_content(self):
        for ocr, reason in (
            (Mock(return_value=OCRResult(" \n", None)), "empty_ocr"),
            (Mock(return_value=OCRResult("synthetic text", None)), "ocr_unverified"),
            (Mock(side_effect=RuntimeError(PRIVATE)), "ocr_failed"),
        ):
            with self.subTest(reason=reason):
                save = Mock(return_value=SyntheticSavedImage("synthetic.jpg", bytes(1024)))
                recorder = CaptureRecorder(
                    guard=lambda: Decision("ready", WindowTarget(ORCA, 101, 21, TITLE)),
                    frame=lambda target: bytes(64), thumbnail=bytes, ocr=ocr, save=save,
                )
                result = recorder.sample(None, timestamp=NOW)
                self.assertEqual(result.reason, reason)
                self.assertNotIn(TITLE, json.dumps(result.current_entry))
                self.assertNotIn(PRIVATE, json.dumps(result.current_entry))
                self.assertEqual(result.current_entry["ocr_text"], "")
                self.assertNotIn("image_path", result.current_entry)
                save.assert_not_called()

    def test_both_doctor_formats_redact_live_and_historical_content(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            latest = root / "test.jsonl"
            latest.write_text(json.dumps({
                "capture_status": "capture_failed", "capture_error": PRIVATE, "window_title": PRIVATE,
            }))
            windows = SyntheticWindows(stack)
            legacy = stack.enter_context(patch.object(doctor, "get_window_context", create=True))
            legacy.return_value = {
                "focused_title": PRIVATE, "working_title": TITLE,
                "top_windows": [{"owner_name": PRIVATE, "window_title": PRIVATE}],
            }
            stack.enter_context(patch.object(doctor, "get_config", return_value=SETTINGS))
            stack.enter_context(patch.object(doctor, "_latest_log_file", return_value=latest))
            stack.enter_context(patch.object(doctor, "get_images_dir", return_value=root))
            stack.enter_context(patch.object(doctor, "screen_recording_preflight", side_effect=windows.permission))
            for front, permission, expected in (
                (windows.orca_front, True, "ready"),
                (windows.other_front, True, "app_excluded"),
                (windows.orca_front, False, "screen_permission_denied"),
            ):
                windows.front.return_value = front
                windows.permission.return_value = permission
                for args in ([], ["--json"]):
                    with self.subTest(state=expected, args=args):
                        output = StringIO()
                        with patch("sys.argv", ["doctor", *args]), redirect_stdout(output):
                            doctor.main()
                        self.assertNotIn(PRIVATE, output.getvalue())
                        self.assertNotIn(TITLE, output.getvalue())
                        self.assertIn(expected, output.getvalue())
            legacy.assert_not_called()

    def test_probe_a_then_saved_b_does_not_suppress_the_next_a(self):
        a, b = bytes(64), bytes([240]) * 64
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def save(frame, stamp):
                dest = root / f"{stamp:%H%M%S}.jpg"
                dest.write_bytes(frame)
                return SyntheticSavedImage(str(dest), frame)

            recorder = CaptureRecorder(
                guard=lambda: Decision("ready", WindowTarget(ORCA, 101, 21, TITLE)),
                probe=lambda target: a, frame=Mock(side_effect=[b, a]), thumbnail=bytes,
                ocr=lambda frame: OCRResult("synthetic text", 0.9), save=save,
            )
            first = recorder.sample(None, timestamp=NOW)
            second = recorder.sample(first.current_entry, timestamp=NOW + timedelta(seconds=10))
            third = recorder.sample(second.current_entry, timestamp=NOW + timedelta(seconds=20))
            self.assertEqual([first.reason, second.reason, third.reason], ["captured", "captured", "unchanged"])
            self.assertEqual(Path(first.current_entry["image_path"]).read_bytes(), b)
            self.assertEqual(Path(second.current_entry["image_path"]).read_bytes(), a)
            self.assertEqual(second.current_entry["image_path"], third.current_entry["image_path"])
            self.assertEqual(len(list(root.glob("*.jpg"))), 2)

    def test_real_ax_policy_allows_inspectable_synthetic_orca_and_keeps_other_exclusions(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            windows = SyntheticWindows(stack)
            service = ActivityService(load_runtime_settings(SETTINGS), timeline=Timeline(Path(tmp)))
            recorder = service._recorder
            a, b = bytes(64), bytes([240]) * 64
            recorder.probe = Mock(side_effect=[a, a, b])
            recorder.frame = Mock(side_effect=[a, b])
            recorder.thumbnail = bytes
            recorder.ocr = Mock(return_value=OCRResult("synthetic workspace text", 0.9))
            recorder.save = Mock(side_effect=lambda image, stamp: SyntheticSavedImage("synthetic.jpg", image))

            first = service.sample(None, NOW)
            second = service.sample(first.current_entry, NOW + timedelta(seconds=10))
            third = service.sample(second.current_entry, NOW + timedelta(seconds=20))
            self.assertEqual([first.reason, second.reason, third.reason], ["captured", "unchanged", "captured"])
            self.assertEqual(recorder.save.call_count, 2)

            windows.attrs["text", "AXRole"] = "AXWebArea"
            self.assertEqual(service.sample(third.current_entry, NOW + timedelta(seconds=30)).reason, "target_unknown")
            windows.attrs["text", "AXRole"] = "AXStaticText"
            windows.attrs["window", "AXChildren"] = ["text"] * 161
            self.assertEqual(service.sample(None, NOW + timedelta(seconds=40)).reason, "target_unknown")
            windows.attrs["window", "AXChildren"] = ["text"]
            duplicate = {**windows.orca_window, "id": 25}
            windows.quartz.CGWindowListCopyWindowInfo.return_value.append(duplicate)
            self.assertEqual(service.sample(None, NOW + timedelta(seconds=50)).reason, "target_unknown")
            self.assertEqual(recorder.probe.call_count, 3)
            self.assertEqual(recorder.frame.call_count, 2)
            self.assertEqual(recorder.save.call_count, 2)

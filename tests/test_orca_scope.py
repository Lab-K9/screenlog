"""Run the Orca-only path with synthetic front apps, windows, displays and frames."""

import json
import sys
import unittest
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screenlog.activity import ActivityService, Timeline
from screenlog.logger import write_log_entry
from screenlog.frames import SavedFrame
from screenlog.ocr import OCRResult
from screenlog.runtime import load_runtime_settings


ORCA = "com.stablyai.orca"
OTHER = "org.example.other"
PRIVATE = "synthetic-excluded-content"


def listed_window(bundle, pid, window_id, title, x):
    owner = SimpleNamespace(processID=lambda: pid, bundleIdentifier=lambda: bundle)
    return (
        {"pid": pid, "id": window_id, "title": title, "layer": 0, "alpha": 1,
         "owner": bundle, "bounds": {"X": x, "Y": 0, "Width": 1000, "Height": 650}},
        SimpleNamespace(windowID=lambda: window_id, owningApplication=lambda: owner, title=lambda: title),
    )


class OrcaScopeTests(unittest.TestCase):
    def test_overlap_second_display_switch_and_permission_denials(self):
        orca = listed_window(ORCA, 101, 20, "Synthetic Orca", 0)
        overlap = listed_window(OTHER, 102, 21, PRIVATE + "-overlap", 100)
        second_display = listed_window(OTHER, 102, 22, PRIVATE + "-second-display", 1800)
        quartz = SimpleNamespace(
            kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=2,
            kCGNullWindowID=0, kCGWindowOwnerName="owner", kCGWindowOwnerPID="pid",
            kCGWindowLayer="layer", kCGWindowAlpha="alpha", kCGWindowNumber="id", kCGWindowName="title",
            CGWindowListCopyWindowInfo=Mock(return_value=[overlap[0], orca[0], second_display[0]]),
        )
        ax = SimpleNamespace(
            AXIsProcessTrusted=Mock(return_value=True),
            AXUIElementCreateApplication=lambda pid: pid,
            AXUIElementSetMessagingTimeout=Mock(),
        )
        filtered = Mock()
        filtered.contentRect.return_value = SimpleNamespace(size=SimpleNamespace(width=1000, height=650))
        filtered.pointPixelScale.return_value = 1
        filter_builder = Mock()
        select_window = filter_builder.alloc.return_value.initWithDesktopIndependentWindow_
        select_window.return_value = filtered
        shareable = Mock()
        listing = Mock(windows=Mock(return_value=[overlap[1], orca[1], second_display[1]]))
        shareable.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_.side_effect = (
            lambda exclude_desktop, onscreen_only, done: done(listing, None)
        )
        configuration = Mock()
        screenshot = Mock()
        fake_frame = b"synthetic-orca-frame"

        def capture(filter_, config, done):
            # The fake compositor supplies only Orca pixels when a single-window filter is used.
            self.assertIs(filter_, filtered)
            config.setIncludeChildWindows_.assert_called_with(False)
            done(fake_frame, None)

        capture_call = screenshot.captureImageWithFilter_configuration_completionHandler_
        capture_call.side_effect = capture
        kit = SimpleNamespace(
            SCContentFilter=filter_builder, SCShareableContent=shareable,
            SCScreenshotManager=screenshot, SCStreamConfiguration=configuration,
        )
        settings = load_runtime_settings({
            "interval": 10, "allowed_bundle_ids": [ORCA], "interaction_events": False, "file_roots": [],
        })
        front_orca = {"focused_bundle_id": ORCA, "focused_pid": 101, "focused_app": "Orca"}
        front_other = {"focused_bundle_id": OTHER, "focused_pid": 102, "focused_app": PRIVATE}
        stamp = datetime.now().astimezone()

        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(patch.dict(
                sys.modules, Quartz=quartz, ApplicationServices=ax,
                objc=SimpleNamespace(autorelease_pool=nullcontext), ScreenCaptureKit=kit,
            ))
            stack.enter_context(patch("screenlog.privacy.session_status", return_value="ready"))
            front = stack.enter_context(patch("screenlog.privacy.get_focused_app_context", return_value=front_orca))
            permission = stack.enter_context(patch("screenlog.privacy.screen_recording_preflight", return_value=True))
            title = stack.enter_context(patch(
                "screenlog.privacy._window_title_if_safe", return_value=("ready", "Synthetic Orca"),
            ))
            tap = stack.enter_context(patch("screenlog.activity.InteractionTap"))
            service = ActivityService(settings, timeline=Timeline(root / "events"))
            service._recorder.thumbnail = Mock(side_effect=lambda frame: frame)
            service._recorder.ocr = Mock(return_value=OCRResult("synthetic Orca OCR", 0.9))
            image_path = root / "only-orca.jpg"

            def save_image(frame, timestamp):
                image_path.write_bytes(frame)
                return SavedFrame(str(image_path), frame)

            service._recorder.save = Mock(side_effect=save_image)

            current = service.sample(None, stamp).current_entry
            unchanged = service.sample(current, stamp + timedelta(seconds=10))
            self.assertEqual(unchanged.reason, "unchanged")
            front.return_value = front_other
            switched = service.sample(unchanged.current_entry, stamp + timedelta(seconds=20))
            self.assertEqual(switched.reason, "app_excluded")

            front.return_value = front_orca
            permission.return_value = False
            denied = service.sample(switched.current_entry, stamp + timedelta(seconds=30))
            self.assertEqual(denied.reason, "screen_permission_denied")
            permission.return_value = True
            ax.AXIsProcessTrusted.return_value = False
            denied_ax = service.sample(denied.current_entry, stamp + timedelta(seconds=40))
            self.assertEqual(denied_ax.reason, "accessibility_denied")
            ax.AXIsProcessTrusted.return_value = True

            # The front app switches after the probe. Discard it before OCR or persistence.
            front.side_effect = [front_orca, front_orca, front_other]
            raced = service.sample(denied_ax.current_entry, stamp + timedelta(seconds=50))
            self.assertEqual(raced.reason, "app_excluded")

            log_path = root / "legacy.jsonl"
            for entry in [switched.to_write, denied.to_write, denied_ax.to_write, raced.to_write, raced.current_entry]:
                self.assertTrue(write_log_entry(entry, log_file=log_path))
            rows = [json.loads(line) for path in (root / "events").glob("*.jsonl")
                    for line in path.read_text().splitlines()]
            self.assertEqual(
                [row["status"] for row in rows],
                ["captured", "unchanged", "app_excluded", "screen_permission_denied",
                 "accessibility_denied", "app_excluded"],
            )
            for row in rows[2:]:
                self.assertTrue({"image_path", "ocr_text", "bundle_id", "window_title"}.isdisjoint(row))
            self.assertNotIn(PRIVATE, json.dumps(rows) + log_path.read_text())
            self.assertEqual(image_path.read_bytes(), fake_frame)
            self.assertEqual([path.name for path in root.glob("*.jpg")], [image_path.name])
            self.assertTrue(all(call.args == (orca[1],) for call in select_window.call_args_list))
            self.assertEqual(select_window.call_count, 2)
            self.assertEqual(capture_call.call_count, 4)
            self.assertTrue(all(call.args == (ax, 101) for call in title.call_args_list))
            listing.displays.assert_not_called()
            service._recorder.ocr.assert_called_once_with(fake_frame)
            service._recorder.save.assert_called_once()
            tap.assert_not_called()

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screenlog.frames import WindowFrames
from screenlog.privacy import WindowTarget


TARGET = WindowTarget("org.example.synthetic", 5, 12, "Synthetic window")


def test_window(target, *, pid):
    app = SimpleNamespace(processID=lambda: pid, bundleIdentifier=lambda: target.bundle_id)
    return SimpleNamespace(windowID=lambda: target.window_id, owningApplication=lambda: app, title=lambda: target.title)


class WindowFrameTests(unittest.TestCase):
    def test_capture_does_not_use_window_reused_by_a_different_process(self):
        config = Mock()
        screenshot = Mock()
        listed = SimpleNamespace(windows=lambda: [test_window(TARGET, pid=7)])
        shareable = Mock()
        shareable.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_.side_effect = (
            lambda no_desktop, onscreen, done: done(listed, None)
        )
        library = SimpleNamespace(
            SCContentFilter=Mock(), SCShareableContent=shareable,
            SCScreenshotManager=screenshot, SCStreamConfiguration=config,
        )
        from contextlib import nullcontext

        with patch.dict(sys.modules, ScreenCaptureKit=library, objc=SimpleNamespace(autorelease_pool=nullcontext)):
            self.assertIsNone(WindowFrames().capture(TARGET))

        screenshot.captureImageWithFilter_configuration_completionHandler_.assert_not_called()

    def test_only_approved_single_window_filter_is_captured(self):
        from contextlib import nullcontext

        selected = test_window(TARGET, pid=TARGET.pid)
        listed = SimpleNamespace(windows=lambda: [selected])
        shareable = Mock()
        shareable.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_.side_effect = (
            lambda no_desktop, onscreen, done: done(listed, None)
        )
        filter_builder = Mock()
        approved_filter = filter_builder.alloc.return_value.initWithDesktopIndependentWindow_.return_value
        approved_filter.contentRect.return_value = SimpleNamespace(size=SimpleNamespace(width=100, height=50))
        approved_filter.pointPixelScale.return_value = 2
        screenshot = Mock()
        screenshot.captureImageWithFilter_configuration_completionHandler_.side_effect = (
            lambda filter_, config, done: done("synthetic frame", None)
        )
        configuration = Mock()
        library = SimpleNamespace(
            SCContentFilter=filter_builder, SCShareableContent=shareable,
            SCScreenshotManager=screenshot, SCStreamConfiguration=configuration,
        )
        with patch.dict(sys.modules, ScreenCaptureKit=library, objc=SimpleNamespace(autorelease_pool=nullcontext)):
            frames = WindowFrames()
            self.assertEqual(frames.capture(TARGET), "synthetic frame")
            self.assertEqual(frames.capture(TARGET), "synthetic frame")

        filter_builder.alloc.return_value.initWithDesktopIndependentWindow_.assert_called_once_with(selected)
        config = configuration.alloc.return_value.init.return_value
        config.setWidth_.assert_called_with(200)
        config.setHeight_.assert_called_with(100)
        config.setIncludeChildWindows_.assert_called_with(False)
        config.setShowsCursor_.assert_called_with(False)
        self.assertEqual(screenshot.captureImageWithFilter_configuration_completionHandler_.call_count, 2)

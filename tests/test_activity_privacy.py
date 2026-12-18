import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screenlog.interactions import classify_click
from screenlog.privacy import WindowTarget, _window_title_if_safe, session_status
from screenlog.summarize import split_idle_entries


class SessionPrivacyTests(unittest.TestCase):
    def test_unknown_locked_asleep_secure_and_idle_cannot_be_ready(self):
        data = {
            "kCGSSessionOnConsoleKey": True,
            "kCGSessionLoginDoneKey": True,
            "kCGSSessionUserIDKey": os.getuid(),
        }
        quartz = SimpleNamespace(
            CGSessionCopyCurrentDictionary=Mock(return_value=data),
            CGMainDisplayID=lambda: 1,
            CGDisplayIsAsleep=Mock(return_value=False),
        )
        secure = Mock(return_value=False)
        with (
            patch.dict("sys.modules", Quartz=quartz),
            patch("screenlog.privacy._secure_input_check", return_value=secure),
            patch("screenlog.privacy.get_idle_seconds", return_value=0) as idle,
        ):
            self.assertEqual(session_status(600), "ready")
            quartz.CGDisplayIsAsleep.return_value = True
            self.assertEqual(session_status(600), "locked_or_asleep")
            quartz.CGDisplayIsAsleep.return_value = False
            data["CGSSessionScreenIsLocked"] = True
            self.assertEqual(session_status(600), "locked_or_asleep")
            del data["CGSSessionScreenIsLocked"]
            secure.return_value = True
            self.assertEqual(session_status(600), "authentication")
            secure.return_value = False
            idle.return_value = 600
            self.assertEqual(session_status(600), "idle")
            idle.return_value = None
            self.assertEqual(session_status(600), "idle_unknown")
            del data["kCGSessionLoginDoneKey"]
            self.assertEqual(session_status(600), "session_unknown")


def mock_ax():
    return SimpleNamespace(kAXErrorSuccess=0, kAXErrorNoValue=-1, kAXErrorAttributeUnsupported=-2)


class AccessibilityPrivacyTests(unittest.TestCase):
    def test_secure_descendant_and_web_accessibility_are_excluded(self):
        ax = mock_ax()
        attributes = {
            ("app", "AXFocusedWindow"): "window",
            ("app", "AXFocusedUIElement"): "button",
            ("window", "AXTitle"): "ordinary synthetic window",
            ("window", "AXRole"): "AXWindow",
            ("window", "AXChildren"): ["button", "descendant"],
            ("button", "AXRole"): "AXButton",
            ("descendant", "AXRole"): "AXTextField",
            ("descendant", "AXSubrole"): "AXSecureTextField",
        }
        ax.AXUIElementCopyAttributeValue = Mock(
            side_effect=lambda element, attribute, out:
            (0, attributes[element, attribute]) if (element, attribute) in attributes else (-1, None)
        )
        self.assertEqual(_window_title_if_safe(ax, "app"), ("authentication", None))
        attributes["descendant", "AXRole"] = "AXWebArea"
        self.assertEqual(_window_title_if_safe(ax, "app"), ("target_unknown", None))
        queried = {call.args[1] for call in ax.AXUIElementCopyAttributeValue.call_args_list}
        self.assertTrue(queried.isdisjoint({"AXValue", "AXSelectedText", "AXDescription"}))

    def test_menu_item_click_and_wrong_app_or_window_rejection(self):
        ax = mock_ax()
        ax.AXUIElementCreateSystemWide = lambda: "system"
        ax.AXUIElementSetMessagingTimeout = Mock()
        ax.AXUIElementCopyElementAtPosition = Mock(return_value=(0, "element"))
        ax.AXUIElementGetPid = Mock(return_value=(0, 2))
        attributes = {"AXRole": "AXMenuItem", "AXWindow": "window", "AXTitle": "Synthetic"}
        ax.AXUIElementCopyAttributeValue = Mock(
            side_effect=lambda element, attribute, out:
            (0, attributes[attribute]) if attribute in attributes else (-1, None)
        )
        target = WindowTarget("org.example.synthetic", 2, 3, "Synthetic")
        point = SimpleNamespace(x=10, y=20)
        self.assertEqual(classify_click(ax, target, point, menu_possible=True), "menu_item_click")
        ax.AXUIElementGetPid.return_value = (0, 9)
        self.assertIsNone(classify_click(ax, target, point, menu_possible=True))
        ax.AXUIElementGetPid.return_value = (0, 2)
        attributes["AXRole"] = "AXButton"
        attributes["AXTitle"] = "Another window"
        self.assertIsNone(classify_click(ax, target, point, menu_possible=True))


class SummaryCompatibilityTests(unittest.TestCase):
    def test_excluded_segments_are_not_counted_as_work_or_idle(self):
        older_log = {"ocr_text": "legacy"}
        active = {"segment_id": "frame", "frame_id": "present", "ocr_text": "recorded"}
        denied = {"segment_id": "denied", "recording_excluded": True, "duration_minutes": 10}
        idle = {"segment_id": "idle", "recording_excluded": True, "idle": True, "duration_minutes": 4}
        entries, minutes = split_idle_entries([older_log, active, denied, idle])
        self.assertEqual(entries, [older_log, active])
        self.assertEqual(minutes, 4)


class GuardTests(unittest.TestCase):
    def test_excluded_bundle_cannot_override_builtin_block_or_reach_capture_preflight(self):
        from contextlib import nullcontext
        from screenlog.privacy import WindowGuard

        with (
            patch.dict("sys.modules", ApplicationServices=Mock(), Quartz=Mock(),
                       objc=SimpleNamespace(autorelease_pool=nullcontext)),
            patch("screenlog.privacy.session_status", return_value="ready"),
            patch("screenlog.privacy.get_focused_app_context") as focused,
            patch("screenlog.privacy.screen_recording_preflight") as preflight,
        ):
            for bundle, excluded in (
                ("com.apple.Passwords", ()),
                ("org.example.Sensitive", ("org.example.sensitive",)),
            ):
                focused.return_value = {"focused_bundle_id": bundle, "focused_pid": 100}
                decision = WindowGuard(frozenset({bundle}), frozenset(excluded), 600)()
                self.assertEqual(decision.status, "app_excluded")
                self.assertIsNone(decision.target)
            preflight.assert_not_called()

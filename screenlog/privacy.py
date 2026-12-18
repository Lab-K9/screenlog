"""Fail-closed, window-only policy shared by screen and interaction recording."""

import ctypes
import math
import os
import re
import time
from dataclasses import dataclass
from functools import lru_cache

from .idle import get_idle_seconds
from .permissions import screen_recording_preflight
from .window import get_focused_app_context


AUTH_TEXT = re.compile(
    r"pass(?:word|code|key|phrase)|sign[ -]?in|log[ -]?in|authenticate|"
    r"authentication|verification code|unlock|one.time code|"
    r"パスワード|パスキー|認証|確認コード|ロック解除|ログイン|サインイン",
    re.IGNORECASE,
)
AUTH_OWNERS = {"loginwindow", "securityagent", "coreautha", "coreauthui", "authorizationhost"}
DENIED_BUNDLES = {
    "com.apple.loginwindow", "com.apple.securityagent", "com.apple.systempreferences",
    "com.apple.keychainaccess", "com.apple.passwords", "com.apple.finder",
    "com.apple.terminal", "com.screenlog.app", "com.agilebits.onepassword7",
    "com.1password.1password", "com.bitwarden.desktop",
}
DENIED_BUNDLE_PARTS = ("1password", "onepassword", "bitwarden", "keepass", "lastpass", "keychain", "dashlane")


@dataclass(frozen=True)
class WindowTarget:
    bundle_id: str
    pid: int
    window_id: int
    title: str
    app: str = ""

    def log_context(self) -> dict:
        return {
            "focused_app": self.app or self.bundle_id,
            "focused_bundle_id": self.bundle_id,
            "focused_pid": self.pid,
            "focused_title": self.title,
            "working_app": self.app or self.bundle_id,
            "working_bundle_id": self.bundle_id,
            "working_title": self.title,
            "window_id": self.window_id,
            "capture_mode": "working_window",
            "selection_reason": "verified_front_window",
        }


@dataclass(frozen=True)
class Decision:
    status: str
    target: WindowTarget | None = None


@lru_cache(maxsize=1)
def _secure_input_check():
    carbon = ctypes.CDLL(
        "/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox"
    )
    check = carbon.IsSecureEventInputEnabled
    check.argtypes = []
    check.restype = ctypes.c_bool
    return check


def session_status(idle_threshold: int) -> str:
    try:
        import Quartz

        session = Quartz.CGSessionCopyCurrentDictionary()
        if not session:
            return "session_unknown"
        on_console = session.get("kCGSSessionOnConsoleKey")
        login_done = session.get("kCGSessionLoginDoneKey")
        if (
            session.get("CGSSessionScreenIsLocked")
            or on_console in (False, 0)
            or login_done in (False, 0)
            or Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID())
        ):
            return "locked_or_asleep"
        if on_console not in (True, 1) or login_done not in (True, 1) or session.get("kCGSSessionUserIDKey") != os.getuid():
            return "session_unknown"
        if _secure_input_check()():
            return "authentication"
        idle = get_idle_seconds()
        if idle is None or not math.isfinite(idle) or idle < 0:
            return "idle_unknown"
        return "idle" if idle >= idle_threshold else "ready"
    except Exception:
        return "session_unknown"


def _ax_value(ax, element, attribute):
    error, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
    if error in (ax.kAXErrorNoValue, ax.kAXErrorAttributeUnsupported):
        return None
    if error != ax.kAXErrorSuccess:
        raise RuntimeError("AX query failed")
    return value


def _window_title_if_safe(ax, application) -> tuple[str, str | None]:
    window = _ax_value(ax, application, "AXFocusedWindow")
    focused = _ax_value(ax, application, "AXFocusedUIElement")
    if window is None or focused is None:
        return "target_unknown", None

    title = _ax_value(ax, window, "AXTitle")
    if not isinstance(title, str) or not title.strip():
        return "target_unknown", None
    if AUTH_TEXT.search(title):
        return "authentication", None

    # Do not query AXValue, descriptions, selected text or any keyboard data.
    pending = [window] if window == focused else [window, focused]
    remaining = 160
    deadline = time.monotonic() + 0.20
    while pending:
        if remaining <= 0 or time.monotonic() > deadline:
            return "target_unknown", None
        element = pending.pop()
        role = _ax_value(ax, element, "AXRole")
        subrole = _ax_value(ax, element, "AXSubrole")
        if not role or role in {"AXUnknown", "AXWebArea"}:
            return "target_unknown", None
        if role in {"AXSheet", "AXDialog"} or subrole in {
            "AXSecureTextField", "AXDialog", "AXSystemDialog",
        }:
            return "authentication", None
        children = _ax_value(ax, element, "AXChildren")
        if children is None and role not in {
            "AXStaticText", "AXTextField", "AXButton", "AXCheckBox", "AXRadioButton",
            "AXImage", "AXSlider", "AXProgressIndicator",
        }:
            return "ax_children_unavailable", None
        if element == window and not children:
            return "ax_children_unavailable", None
        if children:
            if len(children) > remaining:
                return "target_unknown", None
            pending.extend(children)
        remaining -= 1
    if time.monotonic() > deadline:
        return "target_unknown", None
    return "ready", title


class WindowGuard:
    def __init__(
        self, allowed: frozenset[str], excluded: frozenset[str], idle_threshold: int,
        *, policy_status: str | None = None, permission_checker=None,
    ):
        self.allowed = frozenset(value.casefold() for value in allowed)
        self.excluded = frozenset(value.casefold() for value in excluded)
        self.idle_threshold = idle_threshold
        self.policy_status = policy_status
        self.permission_checker = permission_checker

    @classmethod
    def from_settings(cls, settings, *, permission_checker=None):
        return cls(
            settings.allowed_bundle_ids, settings.excluded_bundle_ids, settings.idle_threshold_seconds,
            policy_status=settings.app_policy_status, permission_checker=permission_checker,
        )

    def __call__(self) -> Decision:
        if self.policy_status is not None:
            return Decision(self.policy_status)
        status = session_status(self.idle_threshold)
        if status != "ready":
            return Decision(status)
        if not self.allowed:
            return Decision("no_allowed_apps")
        try:
            import ApplicationServices as ax
            import objc
            import Quartz

            with objc.autorelease_pool():
                context = get_focused_app_context()
                bundle = context.get("focused_bundle_id")
                pid = context.get("focused_pid")
                if not bundle or not pid:
                    return Decision("target_unknown")
                key = bundle.casefold()
                if (
                    key not in self.allowed or key in self.excluded or key in DENIED_BUNDLES
                    or any(part in key for part in DENIED_BUNDLE_PARTS)
                ):
                    return Decision("app_excluded")
                check_permission = self.permission_checker or screen_recording_preflight
                permission = check_permission()
                if permission is not True:
                    return Decision("screen_permission_denied" if permission is False else "screen_permission_unknown")
                if not ax.AXIsProcessTrusted():
                    return Decision("accessibility_denied")

                windows = Quartz.CGWindowListCopyWindowInfo(
                    Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                    Quartz.kCGNullWindowID,
                )
                if not windows:
                    return Decision("target_unknown")
                candidates = []
                for window in windows:
                    owner = str(window.get(Quartz.kCGWindowOwnerName, "")).casefold()
                    if owner in AUTH_OWNERS:
                        return Decision("authentication")
                    if (
                        window.get(Quartz.kCGWindowOwnerPID) == pid
                        and window.get(Quartz.kCGWindowLayer) == 0
                        and window.get(Quartz.kCGWindowAlpha, 0) > 0
                    ):
                        candidates.append(window)
                if not candidates:
                    return Decision("target_unknown")

                application = ax.AXUIElementCreateApplication(pid)
                ax.AXUIElementSetMessagingTimeout(application, 0.07)
                status, title = _window_title_if_safe(ax, application)
                if status != "ready":
                    return Decision(status)
                candidate = candidates[0]
                window_id = candidate.get(Quartz.kCGWindowNumber)
                if (
                    not window_id or title != candidate.get(Quartz.kCGWindowName)
                    or any(title == other.get(Quartz.kCGWindowName) for other in candidates[1:])
                ):
                    return Decision("target_unknown")
                if get_focused_app_context().get("focused_pid") != pid:
                    return Decision("target_changed")
                return Decision("ready", WindowTarget(
                    bundle, pid, int(window_id), title, str(context.get("focused_app") or bundle)
                ))
        except Exception:
            return Decision("target_unknown")

"""Opt-in mouse-only listen tap. Coordinates are used transiently for AX hit-testing."""

import threading
from datetime import datetime


def classify_click(ax, target, point, *, menu_possible: bool):
    system = ax.AXUIElementCreateSystemWide()
    ax.AXUIElementSetMessagingTimeout(system, 0.07)
    error, element = ax.AXUIElementCopyElementAtPosition(system, point.x, point.y, None)
    if error != ax.kAXErrorSuccess or element is None:
        return None
    error, pid = ax.AXUIElementGetPid(element, None)
    if error != ax.kAXErrorSuccess or pid != target.pid:
        return None
    error, role = ax.AXUIElementCopyAttributeValue(element, "AXRole", None)
    if error != ax.kAXErrorSuccess or not role or role == "AXUnknown":
        return None
    error, subrole = ax.AXUIElementCopyAttributeValue(element, "AXSubrole", None)
    if error not in (ax.kAXErrorSuccess, ax.kAXErrorNoValue, ax.kAXErrorAttributeUnsupported):
        return None
    if subrole == "AXSecureTextField" or role in {"AXSheet", "AXDialog"}:
        return None
    if menu_possible and role == "AXMenuItem":
        return "menu_item_click"
    error, window = ax.AXUIElementCopyAttributeValue(element, "AXWindow", None)
    if error != ax.kAXErrorSuccess or window is None:
        return None
    error, title = ax.AXUIElementCopyAttributeValue(window, "AXTitle", None)
    return "click" if error == ax.kAXErrorSuccess and title == target.title else None


class InteractionTap:
    def __init__(self, *, guard, emit, status):
        self.guard = guard
        self.emit = emit
        self.status = status
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="screenlog-mouse")

    def start(self):
        self._thread.start()

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)

    def _run(self):
        try:
            import ApplicationServices as ax
            import CoreFoundation as cf
            import Quartz as q
            import objc

            if not q.CGPreflightListenEventAccess() or not ax.AXIsProcessTrusted():
                self.status("permission_denied")
                return
            buttons = {q.kCGEventLeftMouseDown: "primary", q.kCGEventRightMouseDown: "secondary",
                       q.kCGEventOtherMouseDown: "other"}

            def callback(proxy, event_type, event, refcon):
                if event_type in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
                    self.status("interrupted")
                    if not self._stop.is_set() and q.CGPreflightListenEventAccess():
                        q.CGEventTapEnable(tap, True)
                    return event
                if self._stop.is_set() or event_type not in buttons:
                    return event
                try:
                    with objc.autorelease_pool():
                        observed = datetime.now().astimezone()
                        decision = self.guard()
                        target = decision.target
                        if decision.status != "ready" or target is None:
                            return event
                        event_pid = q.CGEventGetIntegerValueField(event, q.kCGEventTargetUnixProcessID)
                        if event_pid not in (0, target.pid):
                            return event
                        operation = classify_click(
                            ax, target, q.CGEventGetLocation(event), menu_possible=buttons[event_type] == "primary"
                        )
                        if operation is not None and self.guard() == decision:
                            self.emit(observed, operation, buttons[event_type], target)
                except Exception:
                    self.status("event_unavailable")
                return event

            tap = q.CGEventTapCreate(
                q.kCGSessionEventTap, q.kCGTailAppendEventTap, q.kCGEventTapOptionListenOnly,
                sum(1 << event_type for event_type in buttons), callback, None
            )
            if tap is None:
                self.status("tap_unavailable")
                return
            source = cf.CFMachPortCreateRunLoopSource(None, tap, 0)
            loop = cf.CFRunLoopGetCurrent()
            cf.CFRunLoopAddSource(loop, source, cf.kCFRunLoopDefaultMode)
            self.status("listening")
            try:
                while not self._stop.is_set():
                    cf.CFRunLoopRunInMode(cf.kCFRunLoopDefaultMode, 0.5, False)
                    if not q.CGEventTapIsEnabled(tap):
                        self.status("tap_unavailable")
                        break
            finally:
                q.CGEventTapEnable(tap, False)
                cf.CFRunLoopRemoveSource(loop, source, cf.kCFRunLoopDefaultMode)
        except Exception:
            self.status("tap_unavailable")

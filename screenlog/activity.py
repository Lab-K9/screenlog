"""Shared runtime for screen observations, optional events, and retention."""

import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .config import CONFIG_DIR
from .file_activity import FileActivity
from .frames import WindowFrames, save_jpeg, thumbnail
from .images import get_images_dir
from .interactions import InteractionTap
from .logger import append_json_line, cleanup_old_logs
from .ocr import extract_image_text
from .privacy import Decision, WindowGuard
from .recorder import CaptureCycleResult, CaptureRecorder
from .window import get_focused_app_context


PROBE_SECONDS = 10


class Timeline:
    def __init__(self, directory: Path):
        self.directory = directory
        self.session_id = uuid4().hex
        self._sequence = 0
        self._lock = threading.Lock()

    def emit(self, kind: str, timestamp: datetime, **fields) -> bool:
        timestamp = timestamp.astimezone()
        with self._lock:
            self._sequence += 1
            event = {
                "schema_version": 1,
                "kind": kind,
                "observed_at": timestamp.isoformat(),
                "session_id": self.session_id,
                "sequence": self._sequence,
                "event_id": uuid4().hex,
                **fields,
            }
            try:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                append_json_line(self.directory / f"{timestamp:%Y-%m-%d}.jsonl", event)
                return True
            except (OSError, ValueError):
                print("ScreenLog: timeline write unavailable")
                return False


class ActivityService:
    def __init__(self, settings, *, enable_interactions=True, timeline=None):
        self.timeline = timeline or Timeline(CONFIG_DIR / "events")
        self.app_policy_status = settings.app_policy_status
        self._probe_seconds = settings.interval
        self._guard = WindowGuard(settings.allowed_bundle_ids, settings.excluded_bundle_ids, settings.idle_threshold_seconds)
        self._recording = threading.Lock()
        self._paused = threading.Event()
        self._last_probe: datetime | None = None
        self._frames = WindowFrames()
        self._files = FileActivity(settings.file_roots, (*settings.excluded_file_paths, CONFIG_DIR))
        self._last_file_probe: datetime | None = None
        self._input = None
        self._recorder = CaptureRecorder(
            guard=self.guard, frame=self._frames.capture, probe=self._frames.probe, thumbnail=thumbnail,
            ocr=extract_image_text, save=self._save,
            flush_interval_seconds=settings.flush_interval,
        )
        if settings.interaction_events and enable_interactions and self.app_policy_status is None:
            self._input = InteractionTap(
                guard=self.guard,
                emit=self._interaction,
                status=lambda status: self.timeline.emit("interaction_state", datetime.now(), status=status),
            )
            self._input.start()

    def guard(self):
        if self._paused.is_set():
            return Decision("paused")
        if self.app_policy_status is not None:
            return Decision(self.app_policy_status)
        decision = self._guard()
        return Decision("paused") if self._paused.is_set() else decision

    def _save(self, image, timestamp):
        with self._recording:
            if self._paused.is_set():
                return None
            return save_jpeg(image, timestamp, get_images_dir())

    def _interaction(self, stamp, operation, button, target):
        with self._recording:
            if not self._paused.is_set():
                self.timeline.emit(
                    "interaction", stamp, operation=operation, button=button,
                    bundle_id=target.bundle_id, window_id=target.window_id, pid=target.pid,
                )

    def set_paused(self, paused: bool):
        with self._recording:
            if paused:
                self._paused.set()
            else:
                self._paused.clear()
            self.timeline.emit("recording_state", datetime.now(), status="paused" if paused else "resumed")

    def reset(self):
        """Call while holding the runtime capture lock or between CLI samples."""
        self._frames.reset()
        self._recorder.reset()
        self._files.reset()
        self._last_probe = None
        self._last_file_probe = None

    def close(self):
        with self._recording:
            self._paused.set()
            self.timeline.emit("recording_state", datetime.now(), status="stopped")
        if self._input is not None:
            self._input.close()

    def cleanup(self, days):
        return cleanup_old_logs(days, directory=self.timeline.directory)

    def sample(self, previous, timestamp=None):
        stamp = (timestamp or datetime.now()).astimezone()
        gap = self._last_probe is not None and not (
            0 <= (stamp.timestamp() - self._last_probe.timestamp()) <= self._probe_seconds + 5
        )
        if gap:
            self.timeline.emit(
                "screen_gap", stamp, status="missed_probes", previous_observed_at=self._last_probe.isoformat()
            )
            self.reset()
        self._last_probe = stamp
        result = self._recorder.sample(None if gap else previous, timestamp=stamp)
        if gap:
            result = CaptureCycleResult(previous, result.current_entry, result.reason)

        with self._recording:
            current = result.current_entry
            fields = {
                "status": result.reason,
                "segment_id": current["segment_id"],
            }
            if result.reason in {"captured", "unchanged"}:
                fields.update(
                    bundle_id=current["working_bundle_id"], window_id=current["window_id"],
                    pid=current["focused_pid"],
                    frame_id=current["frame_id"],
                    image_path=current["image_path"],
                    ocr_status=current["capture_status"],
                )
            if result.reason == "captured":
                fields.update(window_title=current["working_title"], ocr_text=current["ocr_text"])
            self.timeline.emit("screen_probe", stamp, **fields)

        if result.reason not in {"captured", "unchanged"}:
            self._frames.reset()
            self._files.reset()
            self._last_file_probe = None
            if self._files.roots:
                self.timeline.emit("file_scan", stamp, status="excluded", reason=result.reason)
        elif self._files.roots and (
            self._last_file_probe is None
            or stamp.timestamp() - self._last_file_probe.timestamp() >= PROBE_SECONDS - 0.2
        ):
            self._sample_files(stamp, current)
        return result

    def _sample_files(self, stamp, current):
        decision = self.guard()
        target = decision.target
        if (
            decision.status != "ready" or target is None
            or (target.bundle_id, target.window_id, target.title)
            != (current["working_bundle_id"], current["window_id"], current["working_title"])
        ):
            self._files.reset()
            self.timeline.emit("file_scan", stamp, status="excluded")
            return
        reports = self._files.sample()
        with self._recording:
            if self.guard() != decision:
                self._files.reset()
                self.timeline.emit("file_scan", stamp, status="excluded")
                return
            self._last_file_probe = stamp
            for root_id, status, changes in reports:
                self.timeline.emit("file_scan", stamp, status=status, root_id=root_id, changes=changes)


def frontmost_pid():
    return get_focused_app_context().get("focused_pid")


def wait_for_probe(started, pid, keep_running, interval=PROBE_SECONDS):
    """Check the front app cheaply once a second, and use a start-to-start cadence."""
    deadline = started + interval
    while keep_running():
        delay = deadline - time.monotonic()
        if delay <= 0:
            return
        time.sleep(min(delay, 1))
        if interval == PROBE_SECONDS and pid is not None:
            next_pid = frontmost_pid()
            if next_pid is not None and next_pid != pid:
                return

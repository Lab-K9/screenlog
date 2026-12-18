"""Change detection and compatible v2 activity segments."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from uuid import uuid4

from .images import frames_similar
from .logger import LogEntry, create_log_entry, update_log_entry
from .privacy import AUTH_TEXT, WindowTarget
from .quality import apply_capture_quality, classify_capture


@dataclass(frozen=True)
class CaptureCycleResult:
    to_write: LogEntry | None
    current_entry: LogEntry
    reason: str


def should_flush_entry(entry: LogEntry, timestamp: datetime, *, flush_interval_seconds: int) -> bool:
    start = datetime.fromisoformat(entry["start_time"])
    return (
        timestamp.astimezone().date() != start.date()
        or (timestamp.astimezone() - start).total_seconds() >= flush_interval_seconds
    )


class CaptureRecorder:
    def __init__(self, *, guard, frame, thumbnail, ocr, save, probe=None, flush_interval_seconds=300):
        self.guard = guard
        self.frame = frame
        self.probe = probe
        self.thumbnail = thumbnail
        self.ocr = ocr
        self.save = save
        self.flush_interval_seconds = flush_interval_seconds
        self._baseline: tuple[WindowTarget, bytes, LogEntry] | None = None

    def reset(self):
        self._baseline = None

    def _advance(self, previous, entry, timestamp, *, reason, continuous=False):
        if continuous and previous is not None and not should_flush_entry(
            previous, timestamp, flush_interval_seconds=self.flush_interval_seconds
        ):
            return CaptureCycleResult(None, update_log_entry(previous, timestamp), reason)
        entry["segment_id"] = uuid4().hex
        return CaptureCycleResult(previous, entry, reason)

    def _excluded(self, previous, timestamp, status):
        self.reset()
        entry = create_log_entry(
            "Unknown", "Unknown", "", timestamp=timestamp,
            window_context={"capture_status": status, "is_suspicious": status != "idle"},
            idle=status == "idle",
        )
        entry["recording_excluded"] = True
        continuous = previous is not None and previous.get("capture_status") == status
        return self._advance(previous, entry, timestamp, reason=status, continuous=continuous)

    def _target_changed(self, target: WindowTarget) -> str | None:
        checked = self.guard()
        if checked.status != "ready":
            return checked.status
        return "target_changed" if checked.target != target else None

    def sample(self, previous: LogEntry | None, *, timestamp: datetime) -> CaptureCycleResult:
        decision = self.guard()
        target = decision.target
        if decision.status != "ready" or target is None:
            return self._excluded(previous, timestamp, decision.status if decision.status != "ready" else "target_unknown")

        failure = "capture_failed"
        try:
            probe = self.probe or self.frame
            preview = probe(target)
            if preview is None:
                return self._excluded(previous, timestamp, failure)
            blocked = self._target_changed(target)
            if blocked:
                return self._excluded(previous, timestamp, blocked)

            failure = "probe_failed"
            signature = self.thumbnail(preview)
            if not signature:
                return self._excluded(previous, timestamp, "probe_failed")
            if self._baseline is not None:
                last_target, last_signature, baseline_entry = self._baseline
                if target == last_target and frames_similar(last_signature, signature):
                    # Preserve the OCR and frame across rotations without encoding the same pixels again.
                    entry = baseline_entry.copy()
                    entry["start_time"] = entry["end_time"] = timestamp.astimezone().isoformat()
                    same_segment = previous is not None and previous.get("frame_id") == entry["frame_id"]
                    return self._advance(previous, entry, timestamp, reason="unchanged", continuous=same_segment)

            failure = "capture_failed"
            image = preview
            if self.probe is not None:
                image = self.frame(target)
                if image is None:
                    return self._excluded(previous, timestamp, failure)
                blocked = self._target_changed(target)
                if blocked:
                    return self._excluded(previous, timestamp, blocked)
            failure = "ocr_failed"
            result = self.ocr(image)
            blocked = self._target_changed(target)
            if blocked:
                return self._excluded(previous, timestamp, blocked)
            if AUTH_TEXT.search(result.text):
                return self._excluded(previous, timestamp, "authentication")
            quality = classify_capture(result.text, screen_recording_allowed=True)
            if quality["capture_status"] != "ok":
                return self._excluded(previous, timestamp, quality["capture_status"])
            confidence = result.confidence
            if confidence is None or not isfinite(confidence) or not 0 < confidence <= 1:
                return self._excluded(previous, timestamp, "ocr_unverified")
            entry = create_log_entry(
                target.app or target.bundle_id, target.title, result.text, result.confidence, timestamp,
                window_context=apply_capture_quality(target.log_context(), quality),
            )
            failure = "image_write_failed"
            saved = self.save(image, timestamp)
            if not saved:
                return self._excluded(previous, timestamp, failure)
            entry["image_path"] = saved.path
            entry["frame_id"] = uuid4().hex
            self._baseline = target, saved.signature, entry
            return self._advance(previous, entry, timestamp, reason="captured")
        except Exception:
            return self._excluded(previous, timestamp, failure)

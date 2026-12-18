#!/usr/bin/env python3
"""ScreenLogの稼働状態とウィンドウ判定を診断するCLI。"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import get_config
from .images import get_images_dir, image_usage
from .logger import get_log_dir
from .permissions import screen_recording_preflight
from .privacy import WindowGuard
from .runtime import load_runtime_settings


_USE_LATEST_LOG = object()
_PUBLIC_CAPTURE_STATUSES = {
    "ok", "empty_ocr", "suspicious_menu_only", "screen_permission_denied", "screen_permission_unknown",
    "accessibility_denied", "capture_failed", "probe_failed", "ocr_failed", "ocr_unverified",
    "image_write_failed", "target_unknown", "target_changed", "ax_children_unavailable", "session_unknown",
    "idle_unknown", "idle", "locked_or_asleep", "authentication", "app_excluded",
    "no_allowed_apps", "allowlist_required", "invalid_allowlist", "paused",
}


def _latest_log_file() -> Path | None:
    log_files = sorted(get_log_dir().glob("*.jsonl"))
    return log_files[-1] if log_files else None


def _latest_log_entry(log_path: Path) -> dict[str, Any] | None:
    """最新ログファイルの末尾から、最後に読めるJSON行を返す。"""
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        return entry if isinstance(entry, dict) else None
    return None


def _latest_log_age_seconds(
    *,
    now: datetime,
    modified_at: datetime | None,
) -> int | None:
    if modified_at is None:
        return None
    return max(0, int((now - modified_at).total_seconds()))


def _health_status(
    *,
    screen_recording_allowed: bool | None,
    latest_log_age_seconds: int | None,
    stale_threshold_seconds: int,
    latest_capture_status: str | None = None,
    latest_capture_suspicious: bool | None = None,
) -> str:
    if screen_recording_allowed is False:
        return "screen_permission_denied"
    if latest_log_age_seconds is None:
        return "no_logs"
    if latest_log_age_seconds > stale_threshold_seconds:
        return "stale_log"
    if latest_capture_status and (
        latest_capture_status != "ok" or latest_capture_suspicious is True
    ):
        return "capture_unhealthy"
    if screen_recording_allowed is None:
        return "permission_unknown"
    return "ok"


def build_doctor_report(
    *,
    now: datetime | None = None,
    latest_log_path: Path | None | object = _USE_LATEST_LOG,
    latest_log_modified_at: datetime | None = None,
    screen_permission_checker=None,
    config: dict[str, Any] | None = None,
    images_dir: Path | None = None,
) -> dict[str, Any]:
    """現在のScreenLog診断レポートを作る。"""
    checked_at = (now or datetime.now().astimezone()).astimezone()
    runtime_config = get_config() if config is None else config
    settings = load_runtime_settings(runtime_config)
    stale_threshold = max(settings.interval, settings.flush_interval) * 2
    permission_check = screen_permission_checker or screen_recording_preflight
    screen_recording_allowed = permission_check()
    decision = WindowGuard.from_settings(settings, permission_checker=lambda: screen_recording_allowed)()

    if latest_log_path is _USE_LATEST_LOG:
        latest_log = _latest_log_file()
    elif latest_log_path is None:
        latest_log = None
    else:
        if not isinstance(latest_log_path, Path):
            latest_log_path = Path(str(latest_log_path))
        latest_log = latest_log_path
    latest_log_info: dict[str, Any] | None = None

    if latest_log is not None:
        stat = latest_log.stat() if latest_log_modified_at is None else None
        modified_at = (
            latest_log_modified_at.astimezone()
            if latest_log_modified_at is not None
            else datetime.fromtimestamp(stat.st_mtime).astimezone()
        )
        age_seconds = _latest_log_age_seconds(
            now=checked_at,
            modified_at=modified_at,
        )
        latest_log_info = {
            "path": str(latest_log),
            "size_bytes": stat.st_size if stat is not None else latest_log.stat().st_size,
            "modified_at": modified_at.isoformat(),
            "age_seconds": age_seconds,
        }

    latest_entry = _latest_log_entry(latest_log) if latest_log is not None else None
    status = latest_entry.get("capture_status") if latest_entry else None
    latest_capture_status = (
        status if isinstance(status, str) and status in _PUBLIC_CAPTURE_STATUSES
        else "unknown" if status is not None else None
    )
    suspicious = latest_entry.get("is_suspicious") if latest_entry else None
    latest_capture_suspicious = suspicious if isinstance(suspicious, bool) else None
    log_age = latest_log_info.get("age_seconds") if latest_log_info else None

    return {
        "checked_at": checked_at.isoformat(),
        "health_status": _health_status(
            screen_recording_allowed=screen_recording_allowed,
            latest_log_age_seconds=log_age,
            stale_threshold_seconds=stale_threshold,
            latest_capture_status=latest_capture_status,
            latest_capture_suspicious=latest_capture_suspicious,
        ),
        "screen_recording_allowed": screen_recording_allowed,
        "stale_threshold_seconds": stale_threshold,
        "latest_capture_status": latest_capture_status,
        "latest_capture_suspicious": latest_capture_suspicious,
        # This diagnostic does not run OCR; report only the current guard decision.
        "current_capture_status": decision.status,
        "latest_log": latest_log_info,
        "images": image_usage(images_dir if images_dir is not None else get_images_dir()),
    }


def _print_human(report: dict[str, Any]) -> None:
    print("ScreenLog Doctor")
    print("================")
    print(f"checked_at: {report['checked_at']}")
    print(f"health: {report.get('health_status') or '-'}")
    print(f"screen_recording_allowed: {report.get('screen_recording_allowed')}")
    print(f"latest_capture_status: {report.get('latest_capture_status') or '-'}")
    print(f"latest_capture_suspicious: {report.get('latest_capture_suspicious')}")
    print(f"current_capture_status: {report.get('current_capture_status') or '-'}")

    latest_log = report.get("latest_log")
    if latest_log:
        print(f"latest_log: {latest_log['path']}")
        print(f"latest_log_modified: {latest_log['modified_at']}")
        print(f"latest_log_age_seconds: {latest_log['age_seconds']}")
        print(f"latest_log_size: {latest_log['size_bytes']} bytes")
    else:
        print("latest_log: none")

    images = report.get("images")
    if images:
        print(f"images: {images['path']}")
        print(f"images_total: {images['total_bytes']} bytes ({images['file_count']} files)")
        print(f"images_oldest_date: {images['oldest_date'] or '-'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="ScreenLog doctor")
    parser.add_argument("--json", action="store_true", help="JSON形式で出力")
    args = parser.parse_args()

    report = build_doctor_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)


if __name__ == "__main__":
    main()

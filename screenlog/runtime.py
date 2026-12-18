"""Runtime settings shared by CLI and menu bar app."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_FLUSH_INTERVAL,
    DEFAULT_IDLE_THRESHOLD_SECONDS,
    DEFAULT_IMAGE_RETENTION_DAYS,
    DEFAULT_INTERVAL,
    DEFAULT_RETENTION_DAYS,
    get_config,
    validate_idle_threshold_seconds,
    validate_image_retention_days,
    validate_interval,
    validate_retention_days,
)


@dataclass(frozen=True)
class RuntimeSettings:
    interval: int
    retention_days: int
    flush_interval: int
    idle_threshold_seconds: int
    image_retention_days: int = DEFAULT_IMAGE_RETENTION_DAYS
    allowed_bundle_ids: frozenset[str] = frozenset()
    excluded_bundle_ids: frozenset[str] = frozenset()
    interaction_events: bool = False
    file_roots: tuple[Path, ...] = ()
    excluded_file_paths: tuple[Path, ...] = ()
    app_policy_error: str | None = None

    @property
    def app_policy_status(self) -> str | None:
        if self.app_policy_error is not None:
            return self.app_policy_error
        return None if self.allowed_bundle_ids else "no_allowed_apps"


APP_POLICY_NOTICES = {
    "allowlist_required": (
        "画面記録停止（許可リスト未設定）",
        "config.json の allowed_bundle_ids に記録を許可するアプリのBundle IDを指定し、ScreenLogを再起動してください。",
    ),
    "invalid_allowlist": (
        "画面記録停止（許可・除外リストの形式エラー）",
        "config.json の allowed_bundle_ids と excluded_bundle_ids をBundle IDの配列に直し、ScreenLogを再起動してください。",
    ),
    "no_allowed_apps": (
        "画面記録停止（許可アプリなし）",
        "記録を再開する場合は、config.json の allowed_bundle_ids に許可するBundle IDを追加し、ScreenLogを再起動してください。",
    ),
}


def load_runtime_settings(config: dict[str, Any] | None = None) -> RuntimeSettings:
    """Load and validate shared ScreenLog runtime settings."""
    source = get_config() if config is None else dict(config)
    interval = validate_interval(int(source.get("interval", DEFAULT_INTERVAL)))
    retention_days = validate_retention_days(
        int(source.get("retention_days", DEFAULT_RETENTION_DAYS))
    )
    flush_interval = validate_interval(
        int(source.get("flush_interval", DEFAULT_FLUSH_INTERVAL))
    )
    idle_threshold_seconds = validate_idle_threshold_seconds(
        int(source.get("idle_threshold_seconds", DEFAULT_IDLE_THRESHOLD_SECONDS))
    )
    image_retention_days = validate_image_retention_days(
        int(source.get("image_retention_days", DEFAULT_IMAGE_RETENTION_DAYS))
    )

    allowed = _strings(source, "allowed_bundle_ids")
    excluded = _strings(source, "excluded_bundle_ids")
    app_policy_error = None
    if allowed is None or excluded is None:
        app_policy_error = "invalid_allowlist"
    elif "allowed_bundle_ids" not in source:
        app_policy_error = "allowlist_required"
    roots = _paths(source, "file_roots", limit=4)
    excluded_paths = _paths(source, "excluded_file_paths", limit=128)

    return RuntimeSettings(
        interval=interval,
        retention_days=retention_days,
        flush_interval=flush_interval,
        idle_threshold_seconds=idle_threshold_seconds,
        image_retention_days=image_retention_days,
        allowed_bundle_ids=frozenset(allowed or ()) if excluded is not None else frozenset(),
        excluded_bundle_ids=frozenset(excluded or ()),
        interaction_events=source.get("interaction_events") is True,
        file_roots=(roots or ()) if excluded_paths is not None else (),
        excluded_file_paths=excluded_paths or (),
        app_policy_error=app_policy_error,
    )


def _strings(source, name):
    values = source.get(name, [])
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        return None
    return tuple(dict.fromkeys(values))


def _paths(source, name, *, limit):
    values = _strings(source, name)
    if values is None or len(values) > limit:
        return None
    paths = tuple(dict.fromkeys(Path(value) for value in values))
    if any(not path.is_absolute() or ".." in path.parts for path in paths):
        return None
    return paths

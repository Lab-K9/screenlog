"""ScreenLog - 設定管理"""

import json
from pathlib import Path

# デフォルト設定
DEFAULT_INTERVAL = 10
DEFAULT_RETENTION_DAYS = 30
DEFAULT_IMAGE_RETENTION_DAYS = 30  # 作業画面の画像の保持日数（文字ログとは独立）
DEFAULT_FLUSH_INTERVAL = 300  # 5分
DEFAULT_IDLE_THRESHOLD_SECONDS = 600  # 10分
MIN_INTERVAL = 10  # 最小間隔（秒）
MIN_RETENTION_DAYS = 1
MIN_IMAGE_RETENTION_DAYS = 1
MIN_IDLE_THRESHOLD_SECONDS = 10  # 最小アイドル判定閾値（秒）

CONFIG_DIR = Path.home() / "Library" / "Application Support" / "ScreenLog"
CONFIG_FILE = CONFIG_DIR / "config.json"


def get_config() -> dict:
    """
    設定ファイルを読み込む。存在しない場合はデフォルト値を返す。

    Returns:
        dict: 設定辞書
    """
    defaults = {
        "interval": DEFAULT_INTERVAL,
        "retention_days": DEFAULT_RETENTION_DAYS,
        "image_retention_days": DEFAULT_IMAGE_RETENTION_DAYS,
        "flush_interval": DEFAULT_FLUSH_INTERVAL,
        "idle_threshold_seconds": DEFAULT_IDLE_THRESHOLD_SECONDS,
    }

    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                user_config = json.load(f)
            if isinstance(user_config, dict):
                defaults.update(user_config)
            else:
                print("Warning: ScreenLog config must be a JSON object")
        except (json.JSONDecodeError, OSError) as e:
            print(f"Warning: Could not read config file {CONFIG_FILE}: {e}")

    return defaults


def save_config(config: dict) -> bool:
    """
    設定をファイルに保存する。

    Args:
        config: 保存する設定辞書

    Returns:
        bool: 保存成功ならTrue
    """
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        return True
    except OSError as e:
        print(f"Warning: Could not save config file {CONFIG_FILE}: {e}")
        return False


def validate_interval(interval: int) -> int:
    """
    間隔値をバリデーションする。

    Args:
        interval: キャプチャ間隔（秒）

    Returns:
        int: バリデーション済みの間隔値

    Raises:
        ValueError: 間隔が不正な場合
    """
    if interval < MIN_INTERVAL:
        raise ValueError(
            f"キャプチャ間隔は{MIN_INTERVAL}秒以上を指定してください（指定値: {interval}秒）"
        )
    return interval


def validate_retention_days(days: int) -> int:
    """
    ログ保持日数をバリデーションする。

    0以下を許すと当日を含む既存ログを削除しうるため、必ず1日以上に制限する。
    """
    if days < MIN_RETENTION_DAYS:
        raise ValueError(
            f"ログ保持日数は{MIN_RETENTION_DAYS}日以上を指定してください（指定値: {days}日）"
        )
    return days


def validate_image_retention_days(days: int) -> int:
    """画像保持日数をバリデーションする（当日分の削除を防ぐため1日以上）。"""
    if days < MIN_IMAGE_RETENTION_DAYS:
        raise ValueError(
            f"画像保持日数は{MIN_IMAGE_RETENTION_DAYS}日以上を指定してください（指定値: {days}日）"
        )
    return days


def validate_idle_threshold_seconds(seconds: int) -> int:
    """
    アイドル（無操作）判定の閾値秒数をバリデーションする。

    Args:
        seconds: 無操作と判定する秒数

    Returns:
        int: バリデーション済みの閾値秒数

    Raises:
        ValueError: 閾値が不正な場合
    """
    if seconds < MIN_IDLE_THRESHOLD_SECONDS:
        raise ValueError(
            f"アイドル判定の閾値は{MIN_IDLE_THRESHOLD_SECONDS}秒以上を指定してください"
            f"（指定値: {seconds}秒）"
        )
    return seconds

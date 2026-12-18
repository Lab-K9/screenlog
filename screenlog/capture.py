"""旧バージョンの一時スクリーンショット管理。新しい取得はframes.pyで行う。"""

import os
import uuid
from pathlib import Path
from datetime import datetime

def get_tmp_dir() -> Path:
    """一時ファイル用ディレクトリを取得"""
    # macOS標準のApplication Supportディレクトリを使用
    tmp_dir = Path.home() / "Library" / "Application Support" / "ScreenLog" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir


def screenshot_file_path(tmp_dir: Path, timestamp: str | None = None) -> Path:
    """衝突しにくい一時スクリーンショットパスを作る。"""
    if timestamp is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    unique = uuid.uuid4().hex[:12]
    return tmp_dir / f"screenshot_{timestamp}_{os.getpid()}_{unique}.png"


def cleanup_tmp_screenshots(
    *,
    max_age_seconds: int = 24 * 60 * 60,
    now: float | None = None,
) -> int:
    """古いScreenLog一時スクリーンショットを削除する。"""
    if max_age_seconds < 0:
        raise ValueError("max_age_seconds must be greater than or equal to 0")

    tmp_dir = get_tmp_dir()
    current_time = now if now is not None else datetime.now().timestamp()
    deleted_count = 0
    for path in tmp_dir.glob("screenshot_*.png"):
        try:
            age_seconds = current_time - path.stat().st_mtime
            if age_seconds > max_age_seconds:
                path.unlink()
                deleted_count += 1
        except FileNotFoundError:
            continue
        except Exception as e:
            print(f"Failed to delete old screenshot: {e}")
    return deleted_count

#!/usr/bin/env python3
"""ScreenLog - メインエントリーポイント"""

import gc
import signal
import sys
import time
import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path

# launchdからの実行時に出力をバッファリングしないようにする
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

from .logger import (
    write_log_entry,
    write_log_entries,
    cleanup_old_logs,
    LogEntry
)
from .config import (
    CONFIG_FILE,
    get_config,
    save_config,
    MIN_INTERVAL,
    validate_idle_threshold_seconds,
    validate_image_retention_days,
    validate_interval,
    validate_retention_days,
)
from .activity import PROBE_SECONDS, ActivityService, frontmost_pid, wait_for_probe
from .images import cleanup_old_images
from .runtime import APP_POLICY_NOTICES, load_runtime_settings
from .capture import cleanup_tmp_screenshots


# グローバルな停止フラグ
running = True


def signal_handler(signum, frame):
    """シグナルハンドラ（SIGINT, SIGTERM）"""
    global running
    print("\nStopping ScreenLog...")
    running = False


def run_loop(
    interval: int,
    retention_days: int,
    flush_interval_seconds: int,
    idle_threshold_seconds: int = 600,
    image_retention_days: int = 30,
    *,
    settings=None,
):
    """
    メインループを実行

    Args:
        interval: キャプチャ間隔（秒）
        retention_days: ログ保持日数
        flush_interval_seconds: 同一画面継続時にログを分割保存する間隔（秒）
        idle_threshold_seconds: 無操作と判定する秒数
        image_retention_days: 作業画面の画像の保持日数（文字ログとは独立）
    """
    global running

    print(f"ScreenLog started. Screen check interval: {interval} seconds.")
    print(f"Log retention: {retention_days} days")
    print(f"Image retention: {image_retention_days} days")
    print(f"Flush interval: {flush_interval_seconds} seconds")
    print(f"Idle threshold: {idle_threshold_seconds} seconds")
    print(f"Logs will be saved to: {Path.home() / 'Library' / 'Application Support' / 'ScreenLog' / 'logs'}")
    print("-" * 60)

    # 起動時に古いログをクリーンアップ
    deleted = cleanup_old_logs(days=retention_days)
    if deleted > 0:
        print(f"Cleaned up {deleted} old log file(s)")
    deleted_images = cleanup_old_images(image_retention_days)
    if deleted_images > 0:
        print(f"Cleaned up {deleted_images} old image folder(s)")
    settings = replace(
        settings or load_runtime_settings(), interval=interval, retention_days=retention_days,
        flush_interval=flush_interval_seconds, idle_threshold_seconds=idle_threshold_seconds,
        image_retention_days=image_retention_days,
    )
    activity = ActivityService(settings)
    print_recording_block(settings.app_policy_status)
    activity.cleanup(retention_days)
    deleted_tmp = cleanup_tmp_screenshots()
    if deleted_tmp > 0:
        print(f"Cleaned up {deleted_tmp} old temporary screenshot(s)")

    # 前回のログエントリを保持（まだファイルに書き込んでいないもの）
    current_entry: LogEntry | None = None
    pending_entries: list[LogEntry] = []
    current_date = datetime.now().date()

    # GC実行カウンター（10回ごとにフルGCを実行）
    capture_count = 0
    GC_INTERVAL = 10

    while running:
        try:
            started = time.monotonic()
            pid = frontmost_pid() if interval == PROBE_SECONDS and activity.app_policy_status is None else None
            # 日付が変わったかチェック
            now = datetime.now()
            if now.date() != current_date:
                # 日付が変わった場合は前回のエントリを書き込む
                if current_entry is not None:
                    pending_entries.append(current_entry)
                    pending_entries = write_log_entries(pending_entries)
                    if pending_entries:
                        print(f"[{now.strftime('%H:%M:%S')}] Date changed - failed to write pending entry")
                    else:
                        print(f"[{now.strftime('%H:%M:%S')}] Date changed - wrote final entry to previous day's log")
                current_entry = None
                current_date = now.date()
                cleanup_old_images(image_retention_days)
                cleanup_old_logs(retention_days)
                activity.cleanup(retention_days)

            result = activity.sample(current_entry, now)
            if result.to_write is not None:
                pending_entries.append(result.to_write)
            current_entry = result.current_entry
            print(f"[{now:%H:%M:%S}] {result.reason}")

            if pending_entries:
                pending_entries = write_log_entries(pending_entries)
                if pending_entries:
                    print(f"[{now.strftime('%H:%M:%S')}] Failed to write pending log entry")

            # 定期的にGCを実行してメモリを解放
            capture_count += 1
            if capture_count >= GC_INTERVAL:
                gc.collect()
                capture_count = 0

            wait_for_probe(started, pid, lambda: running, interval)

        except Exception:
            print("ScreenLog: recording loop failed")
            wait_for_probe(time.monotonic(), None, lambda: running, interval)

    activity.close()

    # 停止時に最後のエントリを書き込む
    if current_entry is not None:
        pending_entries.append(current_entry)
        current_entry = None

    if pending_entries:
        pending_entries = write_log_entries(pending_entries)
        if pending_entries:
            print(f"Failed to write {len(pending_entries)} pending log entry/entries before stopping.")
        else:
            print("Wrote final log entry before stopping.")

    # 最終GC
    gc.collect()
    print("ScreenLog stopped.")


def print_recording_block(status):
    if status in APP_POLICY_NOTICES:
        title, instructions = APP_POLICY_NOTICES[status]
        print(f"{title}\n{instructions}\n設定ファイル: {CONFIG_FILE}")


def main():
    """メインエントリーポイント"""
    # 設定ファイルからデフォルト値を読み込む
    config = get_config()
    settings = load_runtime_settings(config)

    parser = argparse.ArgumentParser(
        description="ScreenLog - 作業ログ自動生成ツール"
    )
    parser.add_argument(
        "-i", "--interval",
        type=int,
        default=settings.interval,
        help="画面確認間隔（秒）。デフォルト: %(default)s"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="1回だけキャプチャして終了"
    )
    parser.add_argument(
        "-r", "--retention",
        type=int,
        default=settings.retention_days,
        help="ログ保持日数。デフォルト: %(default)s"
    )
    parser.add_argument(
        "--flush-interval",
        type=int,
        default=settings.flush_interval,
        help=f"同一画面継続時にログを分割保存する間隔（秒）。最小: {MIN_INTERVAL}秒。デフォルト: %(default)s"
    )
    parser.add_argument(
        "--idle-threshold",
        type=int,
        default=settings.idle_threshold_seconds,
        help="無操作と判定する秒数。以上無操作が続くとスクリーンショット・OCRをスキップする。デフォルト: %(default)s"
    )
    parser.add_argument(
        "--image-retention-days",
        type=int,
        default=settings.image_retention_days,
        help="作業画面の画像の保持日数（文字ログの保持期間とは独立）。デフォルト: %(default)s"
    )
    parser.add_argument(
        "--save-config",
        action="store_true",
        help="現在のオプションを設定ファイルに保存して終了"
    )

    args = parser.parse_args()

    # 間隔のバリデーション
    try:
        validate_interval(args.interval)
        validate_interval(args.flush_interval)
        validate_retention_days(args.retention)
        validate_image_retention_days(args.image_retention_days)
        validate_idle_threshold_seconds(args.idle_threshold)
    except ValueError as e:
        parser.error(str(e))

    # 設定保存モード
    if args.save_config:
        new_config = {
            **config,
            "interval": args.interval,
            "retention_days": args.retention,
            "image_retention_days": args.image_retention_days,
            "flush_interval": args.flush_interval,
            "idle_threshold_seconds": args.idle_threshold,
        }
        if save_config(new_config):
            print("設定を保存しました")
        else:
            print("設定の保存に失敗しました")
            sys.exit(1)
        sys.exit(0)

    # シグナルハンドラを設定
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    if args.once:
        once = ActivityService(
            replace(settings, flush_interval=args.flush_interval, idle_threshold_seconds=args.idle_threshold,
                    file_roots=()),
            enable_interactions=False,
        )
        result = once.sample(None)
        print_recording_block(once.app_policy_status)
        if once.app_policy_status is None:
            print(result.reason)
        saved = write_log_entry(result.current_entry)
        sys.exit(0 if saved and result.reason in {"captured", "unchanged", "idle"} else 1)
    else:
        # ループ実行
        run_loop(
            interval=args.interval,
            retention_days=args.retention,
            flush_interval_seconds=args.flush_interval,
            idle_threshold_seconds=args.idle_threshold,
            image_retention_days=args.image_retention_days,
            settings=settings,
        )


if __name__ == "__main__":
    main()

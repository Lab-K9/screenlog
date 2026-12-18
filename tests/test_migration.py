import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from screenlog.activity import ActivityService, Timeline, wait_for_probe
from screenlog.main import main
from screenlog.runtime import load_runtime_settings


LEGACY = {"interval": 60, "retention_days": 400}


class MigrationTests(unittest.TestCase):
    def test_missing_allowlist_records_only_explanation_and_keeps_old_settings(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_file = root / "config.json"
            original = json.dumps(LEGACY)
            config_file.write_text(original)
            with patch("screenlog.config.CONFIG_FILE", config_file):
                settings = load_runtime_settings()
            timeline = Timeline(root / "events")
            with (
                patch("screenlog.activity.WindowFrames") as frames,
                patch("screenlog.privacy.session_status", return_value="ready") as system,
            ):
                result = ActivityService(settings, timeline=timeline).sample(None)

            self.assertEqual(settings.interval, 60)
            self.assertEqual(settings.retention_days, 400)
            self.assertEqual(config_file.read_text(), original)
            self.assertEqual(result.reason, "allowlist_required")
            frames.return_value.probe.assert_not_called()
            system.assert_not_called()
            row = json.loads(next(timeline.directory.iterdir()).read_text())
            self.assertEqual(row["status"], "allowlist_required")
            self.assertEqual(row["kind"], "screen_probe")
            self.assertTrue({"image_path", "ocr_text", "bundle_id", "window_title"}.isdisjoint(row))

    def test_config_save_preserves_explicit_policy_and_effective_independent_retention(self):
        source = {
            **LEGACY,
            "allowed_bundle_ids": ["org.example.Test"],
            "excluded_bundle_ids": ["org.example.Secret"],
            "interaction_events": False,
            "file_roots": ["/example/synthetic"],
            "excluded_file_paths": ["/example/synthetic/isolated"],
            "image_retention_days": 12,
        }
        with (
            patch("screenlog.main.get_config", return_value=source),
            patch("screenlog.main.save_config", return_value=True) as save,
            patch("sys.argv", ["screenlog", "--save-config", "--flush-interval", "120"]),
            self.assertRaises(SystemExit) as exit_result,
        ):
            main()
        self.assertEqual(exit_result.exception.code, 0)
        saved = save.call_args.args[0]
        self.assertEqual(saved, {**source, "flush_interval": 120, "idle_threshold_seconds": 600})

    def test_explicit_sixty_second_interval_waits_without_app_switch_sampling(self):
        clock = Mock()
        clock.monotonic.side_effect = [0, 1, 59, 60]
        with (
            patch("screenlog.activity.time", clock),
            patch("screenlog.activity.frontmost_pid", return_value=99) as front,
        ):
            wait_for_probe(0, 12, lambda: True, interval=60)
        front.assert_not_called()
        self.assertEqual(clock.sleep.call_count, 3)

    def test_old_interval_does_not_show_false_gap_or_shorten_retention(self):
        from datetime import datetime, timedelta

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            activity = ActivityService(load_runtime_settings(LEGACY), timeline=Timeline(root))
            now = datetime.now().astimezone()
            old = root / f"{now - timedelta(days=200):%Y-%m-%d}.jsonl"
            expired = root / f"{now - timedelta(days=401):%Y-%m-%d}.jsonl"
            old.touch()
            expired.touch()
            self.assertEqual(activity.cleanup(400), 1)
            self.assertTrue(old.is_file())
            self.assertFalse(expired.exists())
            first = activity.sample(None, now)
            activity.sample(first.current_entry, now + timedelta(seconds=60))
            rows = [json.loads(line) for path in root.glob("*.jsonl") for line in path.read_text().splitlines()]
            self.assertEqual([row["kind"] for row in rows], ["screen_probe", "screen_probe"])

    def test_empty_and_invalid_policies_never_start_optional_listener(self):
        for configured, status in (([], "no_allowed_apps"), (None, "invalid_allowlist")):
            with self.subTest(configured=configured):
                settings = load_runtime_settings({
                    **LEGACY, "allowed_bundle_ids": configured, "interaction_events": True,
                })
                with patch("screenlog.activity.InteractionTap") as tap:
                    service = ActivityService(settings)
                    self.assertEqual(service.guard().status, status)
                tap.assert_not_called()

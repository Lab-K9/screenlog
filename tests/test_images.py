import json
import os
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import Quartz
from Foundation import NSURL

from screenlog import images as images_mod
from screenlog.config import DEFAULT_IMAGE_RETENTION_DAYS, DEFAULT_RETENTION_DAYS
from screenlog.doctor import build_doctor_report
from screenlog.images import (
    IMAGE_DIFF_THRESHOLD,
    ImageStore,
    cleanup_old_images,
    image_usage,
)
from screenlog.logger import cleanup_old_logs
from screenlog.ocr import OCRResult
from screenlog.frames import SavedFrame, save_jpeg, thumbnail
from screenlog.privacy import Decision, WindowTarget
from screenlog.recorder import CaptureRecorder
from screenlog.runtime import load_runtime_settings


def make_png(path: Path, width: int, height: int, *, shade: int = 0) -> Path:
    """テスト用に、縞模様のPNGをQuartzで作る。shadeで中身を変えられる。"""
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(
        None, width, height, 8, 0, cs, Quartz.kCGImageAlphaPremultipliedLast
    )
    for i in range(0, width, 50):
        value = ((i // 50 * 40) + shade) % 256 / 255.0
        Quartz.CGContextSetRGBFillColor(ctx, value, 1 - value, 0.5, 1)
        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(i, 0, 50, height))
    image = Quartz.CGBitmapContextCreateImage(ctx)
    url = NSURL.fileURLWithPath_(str(path))
    dest = Quartz.CGImageDestinationCreateWithURL(url, "public.png", 1, None)
    Quartz.CGImageDestinationAddImage(dest, image, None)
    assert Quartz.CGImageDestinationFinalize(dest)
    return path


def image_size(path: Path) -> tuple[int, int]:
    src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    props = Quartz.CGImageSourceCopyPropertiesAtIndex(src, 0, None)
    return int(props["PixelWidth"]), int(props["PixelHeight"])


TS = datetime.fromisoformat("2026-10-01T10:00:00+09:00")


def stub_encoder(src, dest):
    Path(dest).write_bytes(b"jpeg")
    return (10, 10)


class ImageSaveTests(unittest.TestCase):
    def test_image_saved_downscaled_half_width(self):
        with TemporaryDirectory() as tmp:
            src = make_png(Path(tmp) / "src.png", 3024, 1964)
            store = ImageStore(Path(tmp) / "images")
            saved = store.save(str(src), TS)

            self.assertIsNotNone(saved)
            saved_path = Path(saved)
            self.assertTrue(saved_path.is_absolute())
            self.assertEqual(saved_path.parent.name, "2026-10-01")
            self.assertEqual(saved_path.suffix, ".jpg")
            width, height = image_size(saved_path)
            self.assertEqual(width, 1512)
            self.assertAlmostEqual(height, 982, delta=2)

    def test_small_image_not_downscaled(self):
        with TemporaryDirectory() as tmp:
            src = make_png(Path(tmp) / "src.png", 1600, 900)
            store = ImageStore(Path(tmp) / "images")
            saved = store.save(str(src), TS)

            self.assertEqual(image_size(Path(saved)), (1600, 900))

    def test_similar_frame_not_saved(self):
        with TemporaryDirectory() as tmp:
            src = make_png(Path(tmp) / "src.png", 800, 600)
            store = ImageStore(Path(tmp) / "images")
            first = store.save(str(src), TS)
            second = store.save(str(src), TS.replace(minute=1))

            self.assertIsNotNone(first)
            # 未保存のときは直前に保存した同一画面の画像パスを返す
            self.assertEqual(second, first)
            self.assertEqual(len(list((Path(tmp) / "images").rglob("*.jpg"))), 1)

    def test_changed_frame_saved(self):
        with TemporaryDirectory() as tmp:
            a = make_png(Path(tmp) / "a.png", 800, 600, shade=0)
            b = make_png(Path(tmp) / "b.png", 800, 600, shade=120)
            store = ImageStore(Path(tmp) / "images")
            first = store.save(str(a), TS)
            second = store.save(str(b), TS.replace(minute=1))

            self.assertNotEqual(first, second)
            self.assertEqual(len(list((Path(tmp) / "images").rglob("*.jpg"))), 2)

    def test_diff_threshold_is_fixed(self):
        self.assertEqual(IMAGE_DIFF_THRESHOLD, 2.0)
        self.assertTrue(images_mod.frames_similar(bytes([10] * 1024), bytes([11] * 1024)))
        self.assertFalse(images_mod.frames_similar(bytes([10] * 1024), bytes([13] * 1024)))
        self.assertFalse(images_mod.frames_similar(None, bytes([10] * 1024)))

    def test_same_second_filename_does_not_overwrite(self):
        with TemporaryDirectory() as tmp:
            sig = iter([bytes([0] * 1024), bytes([200] * 1024)])
            store = ImageStore(
                Path(tmp) / "images", encoder=stub_encoder, thumbnailer=lambda p: next(sig)
            )
            first = store.save("x.png", TS)
            second = store.save("x.png", TS)
            self.assertNotEqual(first, second)

    def test_save_failure_returns_none_and_keeps_state(self):
        def failing(src, dest):
            raise OSError("No space left on device")

        with TemporaryDirectory() as tmp:
            store = ImageStore(
                Path(tmp) / "images",
                encoder=failing,
                thumbnailer=lambda p: bytes([0] * 1024),
            )
            self.assertIsNone(store.save("x.png", TS))
            self.assertIsNone(store.last_path)


class InMemoryImageCycleTests(unittest.TestCase):
    def test_thumbnail_and_downscale_use_real_synthetic_quartz_image(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = images_mod._load_cg_image(str(make_png(root / "source-a.png", 2000, 600)))
            b = images_mod._load_cg_image(str(make_png(root / "source-b.png", 2000, 600, shade=125)))
            first = Quartz.CGImageSourceCreateImageAtIndex(a, 0, None)
            second = Quartz.CGImageSourceCreateImageAtIndex(b, 0, None)
            self.assertFalse(images_mod.frames_similar(thumbnail(first), thumbnail(second)))
            order = []
            recorder = CaptureRecorder(
                guard=lambda: Decision("ready", WindowTarget("org.example.synthetic", 2, 5, "Test")),
                frame=lambda target: first,
                thumbnail=thumbnail,
                ocr=lambda image: order.append(Quartz.CGImageGetWidth(image)) or OCRResult("sample", 0.9),
                save=lambda image, stamp: save_jpeg(image, stamp, root / "images"),
            )
            result = recorder.sample(None, timestamp=TS)
            self.assertEqual(order, [2000])
            self.assertEqual(result.reason, "captured")
            path = Path(result.current_entry["image_path"])
            self.assertEqual(image_size(path), (1000, 300))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list((root / "images").rglob("*.partial")), [])
            json.dumps(result.current_entry)

    def test_image_failure_retries_same_frame(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            attempts = []

            def save(src, stamp):
                attempts.append(stamp)
                if len(attempts) == 1:
                    raise OSError("private path")
                return SavedFrame(str(root / "success.jpg"), bytes(src))

            recorder = CaptureRecorder(
                guard=lambda: Decision("ready", WindowTarget("org.example.synthetic", 2, 5, "Test")),
                frame=lambda target: bytes(1024),
                thumbnail=lambda frame: frame,
                ocr=lambda image: OCRResult("example", 0.9),
                save=save,
            )
            first = recorder.sample(None, timestamp=TS)
            second = recorder.sample(first.current_entry, timestamp=TS.replace(minute=1))
            self.assertEqual(first.reason, "image_write_failed")
            self.assertNotIn("private path", str(first.current_entry))
            self.assertEqual(second.reason, "captured")
            self.assertEqual(len(attempts), 2)


class ImageRetentionTests(unittest.TestCase):
    def test_default_retention_values(self):
        self.assertEqual(DEFAULT_IMAGE_RETENTION_DAYS, 30)
        settings = load_runtime_settings({})
        self.assertEqual(settings.image_retention_days, 30)
        self.assertEqual(settings.retention_days, DEFAULT_RETENTION_DAYS)
        custom = load_runtime_settings({"retention_days": 400, "image_retention_days": 7})
        self.assertEqual(custom.image_retention_days, 7)
        self.assertEqual(custom.retention_days, 400)

    def test_image_retention_independent_of_log_retention(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            images_dir = root / "images"
            logs_dir = root / "logs"
            for d in ("2026-08-01", "2026-09-01", "2026-09-15", "2026-10-01", "not-a-date"):
                (images_dir / d).mkdir(parents=True)
                (images_dir / d / "a.jpg").write_bytes(b"x")
            logs_dir.mkdir()
            for d in ("2026-08-01", "2026-10-01"):
                (logs_dir / f"{d}.jsonl").write_text("{}\n", encoding="utf-8")

            deleted = cleanup_old_images(
                30, images_dir=images_dir, today=date(2026, 10, 1)
            )

            # 2026-10-01 - 30日 = 2026-09-01。それより古い日付フォルダのみ削除
            self.assertEqual(deleted, 1)
            self.assertFalse((images_dir / "2026-08-01").exists())
            self.assertTrue((images_dir / "2026-09-01").exists())
            self.assertTrue((images_dir / "2026-09-15").exists())
            self.assertTrue((images_dir / "2026-10-01").exists())
            self.assertTrue((images_dir / "not-a-date").exists())
            # 文字ログは画像の掃除では触られない
            self.assertTrue((logs_dir / "2026-08-01.jsonl").exists())

            # 文字ログの掃除（400日）も画像に影響しない
            with patch("screenlog.logger.get_log_dir", return_value=logs_dir):
                cleanup_old_logs(days=400)
            self.assertTrue((images_dir / "2026-09-01").exists())

    def test_cleanup_missing_dir_is_noop(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(
                cleanup_old_images(30, images_dir=Path(tmp) / "none", today=date(2026, 10, 1)),
                0,
            )

    def test_invalid_retention_rejected(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                cleanup_old_images(0, images_dir=Path(tmp), today=date(2026, 10, 1))


class ImageDoctorTests(unittest.TestCase):
    def test_image_usage_empty(self):
        with TemporaryDirectory() as tmp:
            usage = image_usage(Path(tmp) / "none")
            self.assertEqual(usage["total_bytes"], 0)
            self.assertEqual(usage["file_count"], 0)
            self.assertIsNone(usage["oldest_date"])

    def test_doctor_reports_image_usage(self):
        with TemporaryDirectory() as tmp:
            images_dir = Path(tmp) / "images"
            (images_dir / "2026-09-20").mkdir(parents=True)
            (images_dir / "2026-10-01").mkdir(parents=True)
            (images_dir / "2026-09-20" / "a.jpg").write_bytes(b"x" * 100)
            (images_dir / "2026-10-01" / "b.jpg").write_bytes(b"x" * 50)

            with patch("screenlog.doctor.WindowGuard.from_settings") as guard:
                guard.return_value.return_value.status = "allowlist_required"
                report = build_doctor_report(
                    now=datetime.fromisoformat("2026-10-01T10:00:00+09:00"),
                    latest_log_path=None,
                    screen_permission_checker=lambda: True,
                    config={"interval": 60, "flush_interval": 300},
                    images_dir=images_dir,
                )

            usage = report["images"]
            self.assertEqual(usage["total_bytes"], 150)
            self.assertEqual(usage["file_count"], 2)
            self.assertEqual(usage["oldest_date"], "2026-09-20")
            self.assertEqual(usage["path"], str(images_dir))
            json.dumps(report, default=str)


if __name__ == "__main__":
    unittest.main()

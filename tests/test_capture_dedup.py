"""Exercise both comparison paths with synthetic Quartz images and real JPEG saves."""

import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import Quartz

from screenlog.frames import _bitmap, save_jpeg, thumbnail
from screenlog.images import IMAGE_DIFF_THRESHOLD
from screenlog.ocr import OCRResult
from screenlog.privacy import Decision, WindowTarget
from screenlog.recorder import CaptureRecorder


NOW = datetime(2026, 12, 18, 12).astimezone()
TARGET = WindowTarget("com.stablyai.orca", 101, 12, "Synthetic workspace")


def stripe_frame(*, transparent=False):
    width, height = 1800, 1000
    ctx = Quartz.CGBitmapContextCreate(
        None, width, height, 8, width * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
        Quartz.kCGImageAlphaPremultipliedLast,
    )
    for x in range(0, width, 14):
        Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(x, 0, 7, height))
        Quartz.CGContextSetRGBFillColor(ctx, 0, 0, 0, 1)
        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(x + 7, 0, 7, height))
    if transparent:
        Quartz.CGContextClearRect(ctx, Quartz.CGRectMake(300, 0, 115, height))
    return Quartz.CGBitmapContextCreateImage(ctx)


def preview_of(image):
    ctx, pixels = _bitmap(image, 384, 213)
    return Quartz.CGBitmapContextCreateImage(ctx)


class CaptureDedupTests(unittest.TestCase):
    def record_three(self, preview, raw_images, folder):
        body = Mock(side_effect=raw_images)
        ocr = Mock(return_value=OCRResult("synthetic workspace content", 0.9))
        save = Mock(side_effect=lambda image, stamp: save_jpeg(image, stamp, folder))
        recorder = CaptureRecorder(
            guard=lambda: Decision("ready", TARGET),
            probe=lambda target: preview, frame=body, thumbnail=thumbnail, ocr=ocr, save=save,
        )
        results = []
        entry = None
        for seconds in (0, 10, 20):
            result = recorder.sample(entry, timestamp=NOW + timedelta(seconds=seconds))
            results.append(result)
            entry = result.current_entry
        return results, body, ocr, save

    def test_same_opaque_or_transparent_frame_is_written_once(self):
        for transparent in (False, True):
            with self.subTest(transparent=transparent), TemporaryDirectory() as tmp:
                folder = Path(tmp)
                full = stripe_frame(transparent=transparent)
                results, body, ocr, save = self.record_three(preview_of(full), [full] * 3, folder)

                observed = ([r.reason for r in results], ocr.call_count, len(list(folder.rglob("*.jpg"))))
                self.assertEqual(observed, (["captured", "unchanged", "unchanged"], 1, 1))
                body.assert_called_once_with(TARGET)
                save.assert_called_once()
                self.assertEqual(len({r.current_entry["frame_id"] for r in results}), 1)
                self.assertEqual(IMAGE_DIFF_THRESHOLD, 2.0)

    def test_preview_a_original_b_then_original_a_keeps_both_real_jpegs(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            a = stripe_frame()
            ctx, pixels = _bitmap(a, 1800, 1000)
            Quartz.CGContextSetRGBFillColor(ctx, 1, 0, 0, 1)
            Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, 900, 1000))
            b = Quartz.CGBitmapContextCreateImage(ctx)
            results, body, ocr, save = self.record_three(preview_of(a), [b, a, a], folder)
            self.assertEqual(
                ([r.reason for r in results], ocr.call_count, len(list(folder.rglob("*.jpg")))),
                (["captured", "captured", "unchanged"], 2, 2),
            )
            self.assertEqual(body.call_count, 2)
            self.assertEqual(save.call_count, 2)
            paths = [Path(r.current_entry["image_path"]) for r in results]
            self.assertEqual(paths[1], paths[2])
            self.assertNotEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_preview_with_different_alpha_rechecks_original_without_rewriting(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            full = stripe_frame(transparent=True)
            opaque_preview = preview_of(stripe_frame())
            results, body, ocr, save = self.record_three(opaque_preview, [full] * 3, folder)
            self.assertEqual(
                ([r.reason for r in results], ocr.call_count, len(list(folder.rglob("*.jpg")))),
                (["captured", "unchanged", "unchanged"], 1, 1),
            )
            self.assertEqual(body.call_count, 3)
            save.assert_called_once()

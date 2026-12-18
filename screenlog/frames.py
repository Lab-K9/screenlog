"""ScreenCaptureKit single-window images. Probe and OCR input stay in memory."""

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .images import DOWNSCALE_MIN_WIDTH, DOWNSCALE_RATIO, JPEG_QUALITY, THUMBNAIL_SIZE
from .privacy import WindowTarget


PROBE_MAX_PIXELS = 384


@dataclass(frozen=True)
class SavedFrame:
    path: str
    probe_signature: bytes


def probe_dimensions(width: int, height: int) -> tuple[int, int]:
    if max(width, height) <= PROBE_MAX_PIXELS:
        return width, height
    ratio = PROBE_MAX_PIXELS / max(width, height)
    return max(1, round(width * ratio)), max(1, round(height * ratio))


def _await_result(register, timeout: float = 2.0):
    finished = threading.Event()
    result = []

    def complete(value, error):
        result.append(value if error is None else None)
        finished.set()

    register(complete)
    return result[0] if finished.wait(timeout) else None


class WindowFrames:
    def __init__(self):
        self._target = None
        self._filter = None

    def reset(self):
        self._target = None
        self._filter = None

    def probe(self, target: WindowTarget):
        return self.capture(target, probe=True)

    def capture(self, target: WindowTarget, *, probe=False):
        import objc
        from ScreenCaptureKit import SCContentFilter, SCShareableContent, SCScreenshotManager, SCStreamConfiguration

        with objc.autorelease_pool():
            if target != self._target:
                self.reset()
                content = _await_result(
                    lambda done: SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                        True, True, done
                    )
                )
                if content is None:
                    return None
                for window in content.windows():
                    app = window.owningApplication()
                    if (
                        window.windowID() == target.window_id
                        and app is not None and app.processID() == target.pid
                        and app.bundleIdentifier() == target.bundle_id
                        and window.title() == target.title
                    ):
                        self._filter = SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)
                        self._target = target
                        break
            if self._filter is None:
                return None

            rect = self._filter.contentRect()
            scale = self._filter.pointPixelScale()
            width, height = round(rect.size.width * scale), round(rect.size.height * scale)
            if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 34_000_000):
                return None
            if probe:
                width, height = probe_dimensions(width, height)
            config = SCStreamConfiguration.alloc().init()
            config.setWidth_(width)
            config.setHeight_(height)
            config.setShowsCursor_(False)
            config.setIgnoreShadowsSingleWindow_(True)
            config.setIncludeChildWindows_(False)
            image = _await_result(
                lambda done: SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                    self._filter, config, done
                )
            )
            if image is None:
                self.reset()
            return image


def _bitmap(image, width, height):
    import Quartz

    colors = Quartz.CGColorSpaceCreateDeviceRGB()
    alpha = Quartz.kCGImageAlphaPremultipliedLast
    buffer = bytearray(width * height * 4)
    ctx = Quartz.CGBitmapContextCreate(buffer, width, height, 8, len(buffer) // height, colors, alpha)
    if ctx is None:
        raise RuntimeError("Cannot allocate bitmap")
    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationMedium)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, width, height), image)
    return ctx, buffer


def thumbnail(image) -> bytes:
    import Quartz

    # Give an original image the same resize stages as a WindowFrames probe.
    original_size = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    probe_size = probe_dimensions(*original_size)
    if probe_size != original_size:
        resized, buffer = _bitmap(image, *probe_size)
        image = _bitmap_image(resized)
    ctx, pixels = _bitmap(image, THUMBNAIL_SIZE, THUMBNAIL_SIZE)
    return bytes(pixels)


def _bitmap_image(ctx):
    import Quartz

    image = Quartz.CGBitmapContextCreateImage(ctx)
    if image is None:
        raise OSError("Cannot resize image")
    return image


def save_jpeg(image, timestamp, directory: Path) -> SavedFrame:
    import Quartz
    from Foundation import NSMutableData

    width, height = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    probe_signature = thumbnail(image)
    if width > DOWNSCALE_MIN_WIDTH:
        ctx, pixels = _bitmap(image, round(width * DOWNSCALE_RATIO), round(height * DOWNSCALE_RATIO))
        image = _bitmap_image(ctx)
    folder = directory / timestamp.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f"{timestamp:%H%M%S}_{uuid4().hex}.jpg"
    destination = folder / name
    temporary = folder / f".{name}.partial"
    data = NSMutableData.data()
    encoder = Quartz.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    if encoder is None:
        raise OSError("Cannot create JPEG destination")
    Quartz.CGImageDestinationAddImage(
        encoder, image, {Quartz.kCGImageDestinationLossyCompressionQuality: JPEG_QUALITY}
    )
    if not Quartz.CGImageDestinationFinalize(encoder):
        raise OSError("Cannot encode JPEG")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(bytes(data))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return SavedFrame(str(destination), probe_signature)

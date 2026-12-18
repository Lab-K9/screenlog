"""macOS Vision OCR, directly from the approved in-memory image."""

from typing import NamedTuple


class OCRResult(NamedTuple):
    text: str
    confidence: float | None


def extract_image_text(image) -> OCRResult:
    import objc
    import Vision

    with objc.autorelease_pool():
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLanguages_(["ja", "en"])
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        request.setAutomaticallyDetectsLanguage_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
        success, error = handler.performRequests_error_([request], None)
        if not success or error is not None:
            raise RuntimeError("Vision OCR failed")

        texts = []
        total_confidence = 0.0
        remaining = 20000
        for observation in (request.results() or [])[:500]:
            candidates = observation.topCandidates_(1)
            if not candidates:
                continue
            candidate = candidates[0]
            text = candidate.string()[:remaining]
            texts.append(text)
            total_confidence += candidate.confidence()
            remaining -= len(text)
            if remaining <= 0:
                break
        return OCRResult("\n".join(texts), total_confidence / len(texts) if texts else None)

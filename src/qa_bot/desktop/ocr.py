"""Optional OCR and visual assistance interfaces (Tesseract OCR implementation)."""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import List, Optional

from qa_bot.desktop.exceptions import OCRError, OCRUnavailableError
from qa_bot.desktop.models import DesktopBoundingBox, OCRMatch, OCRResult
from qa_bot.desktop.platform import detect_tesseract_binary
from qa_bot.reporting.sanitizer import sanitize_text


class OCRProvider(ABC):
    """Library-agnostic interface for screenshot OCR and visual target matching."""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if the OCR engine and its dependencies are ready."""

    @abstractmethod
    def unavailable_reason(self) -> Optional[str]:
        """Return a human-readable explanation if OCR is unavailable."""

    @abstractmethod
    def extract_text(self, screenshot_path: str | Path) -> OCRResult:
        """Extract text, bounding boxes, and confidence scores from a screenshot."""

    def find_text_targets(
        self,
        screenshot_path: str | Path,
        query: str,
        min_confidence: float = 60.0,
    ) -> List[OCRMatch]:
        """Match visible OCR text against a target description above min_confidence."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        ocr_res = self.extract_text(screenshot_path)
        matches: List[OCRMatch] = []
        for item in ocr_res.matches:
            if item.confidence < min_confidence:
                continue
            hay = item.text.strip().lower()
            if needle == hay or needle in hay:
                matches.append(item)
        return sorted(matches, key=lambda m: m.confidence, reverse=True)


class TesseractOCRProvider(OCRProvider):
    """OCR provider backed by pytesseract and the local Tesseract-OCR binary."""

    def __init__(self, tesseract_cmd: Optional[str] = None) -> None:
        self.explicit_cmd = tesseract_cmd

    def _resolve_binary(self) -> Optional[str]:
        return detect_tesseract_binary(self.explicit_cmd)

    def is_available(self) -> bool:
        try:
            import PIL  # noqa: F401
            import pytesseract  # noqa: F401
        except ImportError:
            return False
        return self._resolve_binary() is not None

    def unavailable_reason(self) -> Optional[str]:
        try:
            import PIL  # noqa: F401
        except ImportError:
            return "Pillow is not installed. Install with: pip install Pillow"
        try:
            import pytesseract  # noqa: F401
        except ImportError:
            return "pytesseract is not installed. Install with: pip install pytesseract"
        if self._resolve_binary() is None:
            return (
                "Tesseract-OCR binary not found. On Windows, install Tesseract-OCR "
                "(e.g. 'winget install UB-Mannheim.TesseractOCR') or set desktop.tesseract_cmd "
                "in your QA Bot configuration. See docs/OCR_SETUP.md."
            )
        return None

    def extract_text(self, screenshot_path: str | Path) -> OCRResult:
        reason = self.unavailable_reason()
        if reason:
            raise OCRUnavailableError(reason)

        path = Path(screenshot_path)
        if not path.is_file():
            raise OCRError(f"Screenshot file not found for OCR: {path}")

        from PIL import Image
        import pytesseract

        binary = self._resolve_binary()
        if binary:
            pytesseract.pytesseract.tesseract_cmd = binary

        try:
            with Image.open(path) as img:
                width, height = img.size
                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        except Exception as exc:
            raise OCRError(f"Tesseract OCR failed on '{path.name}': {exc}") from exc

        matches: List[OCRMatch] = []
        words: List[str] = []
        n = len(data.get("text", []))
        for i in range(n):
            raw_txt = str(data["text"][i] or "").strip()
            if not raw_txt:
                continue
            try:
                conf = float(data["conf"][i])
            except (ValueError, TypeError):
                conf = -1.0
            if conf < 0:
                continue
            left = int(data["left"][i])
            top = int(data["top"][i])
            w = max(1, int(data["width"][i]))
            h = max(1, int(data["height"][i]))
            clean_txt = sanitize_text(raw_txt)
            words.append(clean_txt)
            matches.append(
                OCRMatch(
                    text=clean_txt,
                    confidence=min(100.0, max(0.0, conf)),
                    bounding_box=DesktopBoundingBox(x=left, y=top, width=w, height=h),
                )
            )

        return OCRResult(
            engine_name="tesseract",
            screenshot_path=str(path),
            image_width=width,
            image_height=height,
            full_text=" ".join(words),
            matches=matches,
        )

"""Domain exceptions for Windows desktop automation, OCR, and coordinate safety."""


class DesktopError(Exception):
    """Base exception for desktop automation operations."""


class UnsupportedPlatformError(DesktopError):
    """Raised when Windows desktop automation is invoked on a non-Windows or unsupported session."""


class DesktopDependencyError(DesktopError):
    """Raised when required Windows desktop automation libraries are missing."""


class WindowNotFoundError(DesktopError):
    """Raised when a target desktop window cannot be found or is no longer available."""


class ControlNotFoundError(DesktopError):
    """Raised when a semantic UI Automation control cannot be found or is ambiguous."""


class CoordinateSafetyError(DesktopError):
    """Raised when coordinate-based fallback fails bounds, freshness, or target safety checks."""


class OCRError(DesktopError):
    """Base exception for OCR and visual assistance failures."""


class OCRUnavailableError(OCRError):
    """Raised when OCR is requested but Tesseract/Pillow dependencies or binary are missing."""

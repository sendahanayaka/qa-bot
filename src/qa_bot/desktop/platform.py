"""Windows platform, session, screen bounds, and dependency detection utilities."""

import ctypes
import importlib.util
import os
from pathlib import Path
import shutil
import sys
from typing import Optional, Tuple

from qa_bot.desktop.exceptions import DesktopDependencyError, UnsupportedPlatformError
from qa_bot.desktop.models import DesktopBoundingBox


def check_windows_support(require_pywinauto: bool = True) -> None:
    """Validate that the current environment supports Windows desktop UI Automation."""
    if sys.platform != "win32":
        raise UnsupportedPlatformError(
            f"Windows desktop automation is only supported on Windows (current platform: '{sys.platform}'). "
            "Browser CDP automation remains available on all platforms."
        )

    # Check interactive desktop / session availability on Windows (e.g. Session 0 service isolation)
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hdesk = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())  # type: ignore[attr-defined]
        if not hdesk:
            raise UnsupportedPlatformError(
                "No active Windows interactive desktop session detected. "
                "Run QA Bot inside an unlocked interactive Windows user session."
            )
    except UnsupportedPlatformError:
        raise
    except Exception:
        # Non-fatal if ctypes desktop query is unavailable in a mocked environment
        pass

    if require_pywinauto and importlib.util.find_spec("pywinauto") is None:
        raise DesktopDependencyError(
            "Missing required dependency 'pywinauto' for Windows UI Automation. "
            "Install it on Windows with: pip install pywinauto"
        )


def get_screen_bounds() -> DesktopBoundingBox:
    """Return the virtual desktop screen bounds (origin_x, origin_y, width, height) in pixels."""
    if sys.platform != "win32":
        raise UnsupportedPlatformError(
            f"Screen bounds query requires Windows (current platform: '{sys.platform}')."
        )
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    # Virtual screen metrics support multi-monitor setups cleanly
    sm_xvirtualscreen = 76
    sm_yvirtualscreen = 77
    sm_cxvirtualscreen = 78
    sm_cyvirtualscreen = 79
    vx = int(user32.GetSystemMetrics(sm_xvirtualscreen))
    vy = int(user32.GetSystemMetrics(sm_yvirtualscreen))
    vw = int(user32.GetSystemMetrics(sm_cxvirtualscreen))
    vh = int(user32.GetSystemMetrics(sm_cyvirtualscreen))
    if vw <= 0 or vh <= 0:
        vw = int(user32.GetSystemMetrics(0))
        vh = int(user32.GetSystemMetrics(1))
        vx, vy = 0, 0
    return DesktopBoundingBox(x=vx, y=vy, width=max(1, vw), height=max(1, vh))


def detect_tesseract_binary(explicit_path: Optional[str] = None) -> Optional[str]:
    """Locate the Tesseract OCR executable if installed on the system."""
    if explicit_path:
        p = Path(explicit_path)
        if p.is_file():
            return str(p)
        return None

    which_hit = shutil.which("tesseract")
    if which_hit:
        return which_hit

    common_paths = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for candidate in common_paths:
        if Path(candidate).is_file():
            return candidate
    return None


def capture_pil_screenshot(bbox: Optional[Tuple[int, int, int, int]] = None):
    """Capture a PIL Image of the full virtual screen or a (left, top, right, bottom) region."""
    try:
        from PIL import ImageGrab
    except ImportError as exc:
        raise DesktopDependencyError(
            "Pillow is required for desktop screenshots. Install with: pip install Pillow"
        ) from exc

    if sys.platform == "win32":
        return ImageGrab.grab(bbox=bbox, all_screens=(bbox is None))
    return ImageGrab.grab(bbox=bbox)

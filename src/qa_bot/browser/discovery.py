"""Browser installation discovery for Google Chrome and Microsoft Edge on Windows."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
from typing import List, Optional

from qa_bot.browser.exceptions import BrowserNotFoundError


@dataclass(frozen=True)
class BrowserExecutable:
    """Represents a discovered Chromium-based browser executable."""

    channel: str
    path: Path


def _query_windows_app_path(exe_name: str) -> Optional[Path]:
    """Query Windows Registry App Paths for a browser executable."""
    if sys.platform != "win32":
        return None

    try:
        import winreg
    except ImportError:
        return None

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "")
                if value:
                    candidate = Path(str(value).strip('"'))
                    if candidate.is_file():
                        return candidate
        except OSError:
            continue
    return None


def _candidate_paths_for_channel(channel: str) -> List[Path]:
    """Return standard Windows filesystem candidate paths for a browser channel."""
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app_data = os.environ.get("LOCALAPPDATA", "")

    candidates: List[Path] = []
    if channel == "chrome":
        candidates.extend([
            Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ])
        if local_app_data:
            candidates.append(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif channel == "edge":
        candidates.extend([
            Path(program_files_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(program_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ])
        if local_app_data:
            candidates.append(Path(local_app_data) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    return candidates


def detect_installed_browsers() -> List[BrowserExecutable]:
    """Detect all installed Chrome and Edge browser installations."""
    found: List[BrowserExecutable] = []
    seen_paths: set[Path] = set()

    for channel, exe_name in (("chrome", "chrome.exe"), ("edge", "msedge.exe")):
        reg_path = _query_windows_app_path(exe_name)
        if reg_path and reg_path.resolve() not in seen_paths:
            seen_paths.add(reg_path.resolve())
            found.append(BrowserExecutable(channel=channel, path=reg_path.resolve()))
            continue

        which_path = shutil.which(exe_name) or shutil.which(channel)
        if which_path:
            p = Path(which_path).resolve()
            if p.is_file() and p not in seen_paths:
                seen_paths.add(p)
                found.append(BrowserExecutable(channel=channel, path=p))
                continue

        for candidate in _candidate_paths_for_channel(channel):
            if candidate.is_file() and candidate.resolve() not in seen_paths:
                seen_paths.add(candidate.resolve())
                found.append(BrowserExecutable(channel=channel, path=candidate.resolve()))
                break

    return found


def resolve_browser_executable(
    channel: str = "chrome",
    executable_path: Optional[str | Path] = None,
) -> BrowserExecutable:
    """Resolve the browser executable to launch.

    Args:
        channel: 'chrome', 'edge', or 'auto'.
        executable_path: Optional explicit path to a Chromium-based executable.
    """
    if executable_path:
        explicit = Path(executable_path).expanduser()
        if not explicit.is_file():
            raise BrowserNotFoundError(f"Configured browser executable not found: {explicit}")
        inferred_channel = "edge" if "edge" in explicit.name.lower() else "chrome"
        return BrowserExecutable(channel=inferred_channel, path=explicit.resolve())

    normalized = channel.strip().lower()
    if normalized not in ("chrome", "edge", "auto"):
        raise BrowserNotFoundError(
            f"Unsupported browser channel '{channel}'. Expected 'chrome', 'edge', or 'auto', "
            "or provide an explicit --executable-path."
        )

    installed = detect_installed_browsers()
    if not installed:
        raise BrowserNotFoundError(
            "No supported Chromium browser (Google Chrome or Microsoft Edge) was found. "
            "Install Chrome or Edge, or specify --executable-path."
        )

    if normalized == "auto":
        return installed[0]

    for entry in installed:
        if entry.channel == normalized:
            return entry

    available = ", ".join(b.channel for b in installed)
    raise BrowserNotFoundError(
        f"Requested browser '{normalized}' is not installed. Available browsers: {available}."
    )

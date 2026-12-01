"""Browser launch, CDP endpoint discovery, session persistence, and lifecycle management."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any, Dict, Optional
import urllib.error
import urllib.request

from pydantic import BaseModel

from qa_bot.browser.discovery import BrowserExecutable, resolve_browser_executable
from qa_bot.browser.exceptions import (
    BrowserLaunchError,
    BrowserStartupTimeoutError,
    CDPConnectionError,
)
from qa_bot.core.run_id import generate_run_id
from qa_bot.logging.setup import get_logger
from qa_bot.paths.manager import AppPaths

logger = get_logger("browser.launcher")


class BrowserSessionInfo(BaseModel):
    """Persisted metadata for an active QA Bot-managed browser session."""

    pid: int
    channel: str
    executable_path: str
    port: int
    browser_ws_url: str
    user_data_dir: str
    run_id: str


def is_port_available(port: int, host: str = "127.0.0.1") -> bool:
    """Check whether a local TCP port is available for binding."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def find_free_port(host: str = "127.0.0.1") -> int:
    """Allocate a free ephemeral TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def fetch_cdp_json(port: int, endpoint: str = "/json/version", timeout: float = 2.0) -> Any:
    """Query the local CDP HTTP discovery endpoint.

    Strictly connects to 127.0.0.1 only.
    """
    url = f"http://127.0.0.1:{port}{endpoint}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise CDPConnectionError(f"CDP discovery endpoint {url} returned HTTP {resp.status}")
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.URLError as exc:
        raise CDPConnectionError(f"Failed to reach local CDP endpoint {url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CDPConnectionError(f"Malformed JSON from CDP endpoint {url}: {exc}") from exc


def is_process_running(pid: int) -> bool:
    """Check if a specific PID is still alive without affecting unrelated processes."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def terminate_pid(pid: int, timeout: float = 5.0) -> None:
    """Terminate only the specified QA Bot-owned browser PID."""
    if not is_process_running(pid):
        return
    if sys.platform == "win32":
        # Use taskkill on the specific PID (/T for its child renderer processes, /PID <pid> only)
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        import signal

        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and is_process_running(pid):
                time.sleep(0.1)
            if is_process_running(pid):
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class BrowserSessionStore:
    """Manages persistence of the active QA Bot browser session file."""

    def __init__(self, paths: AppPaths) -> None:
        self.session_file = paths.data_dir / "browser_session.json"

    def save(self, info: BrowserSessionInfo) -> None:
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        self.session_file.write_text(info.model_dump_json(indent=2), encoding="utf-8")

    def load(self) -> Optional[BrowserSessionInfo]:
        if not self.session_file.is_file():
            return None
        try:
            data = json.loads(self.session_file.read_text(encoding="utf-8"))
            return BrowserSessionInfo.model_validate(data)
        except Exception:
            return None

    def clear(self) -> None:
        if self.session_file.is_file():
            try:
                self.session_file.unlink()
            except OSError:
                pass


@dataclass
class BrowserLaunchOptions:
    """Configuration for launching a Chromium browser with CDP enabled."""

    channel: str = "chrome"
    executable_path: Optional[str] = None
    headless: bool = False  # Visible/headed by default
    cdp_port: int = 0  # 0 = dynamic free port
    startup_timeout_seconds: int = 15
    user_data_dir: Optional[Path] = None
    initial_url: str = "about:blank"


class BrowserProcessManager:
    """Launches and manages the lifecycle of a dedicated QA Bot Chromium process."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.session_store = BrowserSessionStore(paths)
        self._process: Optional[subprocess.Popen[bytes]] = None
        self._session_info: Optional[BrowserSessionInfo] = None

    @property
    def session_info(self) -> Optional[BrowserSessionInfo]:
        return self._session_info

    def launch(self, options: BrowserLaunchOptions, run_id: Optional[str] = None) -> BrowserSessionInfo:
        """Launch Chrome or Edge with remote debugging and wait for CDP readiness."""
        exe: BrowserExecutable = resolve_browser_executable(
            channel=options.channel,
            executable_path=options.executable_path,
        )

        if options.cdp_port and options.cdp_port > 0:
            if not is_port_available(options.cdp_port):
                raise BrowserLaunchError(
                    f"Configured CDP port {options.cdp_port} is already in use. "
                    "Set cdp_port = 0 to allocate a free port dynamically."
                )
            port = options.cdp_port
        else:
            port = find_free_port()

        profile_dir = options.user_data_dir or (self.paths.data_dir / f"browser_profile_{exe.channel}")
        profile_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            str(exe.path),
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
        ]
        if options.headless:
            cmd.append("--headless=new")
        cmd.append(options.initial_url or "about:blank")

        logger.info("Launching %s (%s) on local CDP port %d", exe.channel, exe.path, port)
        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            self._process = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            raise BrowserLaunchError(f"Failed to launch {exe.channel} at '{exe.path}': {exc}") from exc

        # Poll /json/version until ready or timeout
        deadline = time.monotonic() + max(1, options.startup_timeout_seconds)
        version_data: Optional[Dict[str, Any]] = None
        last_error: Optional[Exception] = None

        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise BrowserLaunchError(
                    f"{exe.channel} exited prematurely with code {self._process.returncode} before CDP was ready."
                )
            try:
                data = fetch_cdp_json(port, "/json/version", timeout=1.0)
                if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
                    version_data = data
                    break
            except CDPConnectionError as exc:
                last_error = exc
            time.sleep(0.2)

        if not version_data:
            self.terminate()
            raise BrowserStartupTimeoutError(
                f"Timed out after {options.startup_timeout_seconds}s waiting for {exe.channel} "
                f"CDP endpoint on 127.0.0.1:{port}. Last error: {last_error}"
            )

        active_run_id = run_id or generate_run_id(prefix="browser")
        self._session_info = BrowserSessionInfo(
            pid=self._process.pid,
            channel=exe.channel,
            executable_path=str(exe.path),
            port=port,
            browser_ws_url=version_data["webSocketDebuggerUrl"],
            user_data_dir=str(profile_dir),
            run_id=active_run_id,
        )
        self.session_store.save(self._session_info)
        logger.info("Browser CDP ready at 127.0.0.1:%d (PID %d)", port, self._process.pid)
        return self._session_info

    def get_active_session(self) -> Optional[BrowserSessionInfo]:
        """Return the active persisted QA Bot browser session if still alive and reachable."""
        info = self._session_info or self.session_store.load()
        if not info:
            return None
        if not is_process_running(info.pid):
            self.session_store.clear()
            return None
        try:
            fetch_cdp_json(info.port, "/json/version", timeout=1.0)
            self._session_info = info
            return info
        except CDPConnectionError:
            return None

    def terminate(self) -> None:
        """Terminate only the QA Bot-launched browser process and clear session state."""
        pid = None
        if self._process is not None:
            pid = self._process.pid
            if self._process.poll() is None:
                try:
                    self._process.terminate()
                    self._process.wait(timeout=3.0)
                except Exception:
                    pass
            self._process = None
        elif self._session_info is not None:
            pid = self._session_info.pid

        if pid and is_process_running(pid):
            terminate_pid(pid)

        self._session_info = None
        self.session_store.clear()

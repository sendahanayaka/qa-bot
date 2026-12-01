"""Real Windows UI Automation integration tests using a deterministic local tkinter fixture.

Run with: pytest -m windows_integration -v
Skip on non-Windows/headless CI with: pytest -m "not windows_integration"
"""

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from qa_bot.config.settings import DesktopConfig
from qa_bot.core.status import EngineType, RunStatus, VerificationStatus
from qa_bot.desktop.coordinates import GuardedCoordinateExecutor
from qa_bot.desktop.engine import WindowsDesktopEngine
from qa_bot.desktop.models import DesktopTargetSpec, ScreenScreenshotContext
from qa_bot.desktop.platform import check_windows_support, get_screen_bounds
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter

_TK_FIXTURE_SCRIPT = """
import ctypes
from ctypes import wintypes
import sys

title = sys.argv[1]
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_BORDER = 0x00800000
WS_VSCROLL = 0x00200000
ES_MULTILINE = 0x0004
ES_AUTOVSCROLL = 0x0040
BS_PUSHBUTTON = 0x00000000
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
IDC_BUTTON = 1001
IDC_EDIT = 1002
IDC_STATUS = 1003

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND

edit_hwnd = None
status_hwnd = None

def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_COMMAND and (wparam & 0xFFFF) == IDC_BUTTON:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(edit_hwnd, buf, 256)
        user32.SetWindowTextW(status_hwnd, "Clicked:" + buf.value)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

wnd_proc_cb = WNDPROC(wnd_proc)
hinst = kernel32.GetModuleHandleW(None)
cls_name = "QABotWinFixture"

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]

wc = WNDCLASSW()
wc.lpfnWndProc = wnd_proc_cb
wc.hInstance = hinst
wc.hbrBackground = 6
wc.lpszClassName = cls_name
user32.RegisterClassW(ctypes.byref(wc))

hwnd = user32.CreateWindowExW(0, cls_name, title, WS_OVERLAPPEDWINDOW | WS_VISIBLE, 120, 120, 460, 320, None, None, hinst, None)
status_hwnd = user32.CreateWindowExW(0, "STATIC", "Ready", WS_CHILD | WS_VISIBLE, 20, 20, 400, 28, hwnd, IDC_STATUS, hinst, None)
edit_hwnd = user32.CreateWindowExW(0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_BORDER | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL, 20, 60, 400, 80, hwnd, IDC_EDIT, hinst, None)
user32.CreateWindowExW(0, "BUTTON", "Run Action", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON, 20, 155, 140, 36, hwnd, IDC_BUTTON, hinst, None)

user32.ShowWindow(hwnd, 5)
user32.UpdateWindow(hwnd)

msg = wintypes.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
"""


def _can_run_windows_uia() -> bool:
    try:
        check_windows_support(require_pywinauto=True)
        return True
    except Exception:
        return False


@pytest.mark.windows_integration
def test_windows_uia_and_hybrid_router_end_to_end(tmp_path):
    if not _can_run_windows_uia():
        pytest.skip("Windows interactive desktop session or pywinauto unavailable.")

    unique_title = f"QA_Bot_Win_Harness_{int(time.time() * 1000)}"
    proc = subprocess.Popen(
        [sys.executable, "-c", _TK_FIXTURE_SCRIPT, unique_title],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
    paths.ensure_directories()
    reporter = RunReporter(paths=paths, emit_terminal=False)
    reporter.start_run(initial_url=unique_title)

    engine = WindowsDesktopEngine(
        paths=paths,
        config=DesktopConfig(backend="uia", action_delay_ms=100),
        run_id=reporter.run_id,
        reporter=reporter,
    )
    router = HybridEngineRouter(desktop_engine=engine, reporter=reporter)

    try:
        # 1. Window discovery
        win_info = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            wins = engine.list_windows(visible_only=True)
            for w in wins:
                if unique_title in w.title:
                    win_info = w
                    break
            if win_info:
                break
            time.sleep(0.25)

        assert win_info is not None, f"Local tkinter window '{unique_title}' was not discovered."
        selected = engine.select_window(handle=win_info.handle)
        assert selected.handle == win_info.handle

        focus_res = engine.focus_window(handle=win_info.handle)
        assert focus_res.executed is True

        # 2. Accessibility inspection
        snap = engine.inspect_window(handle=win_info.handle, max_depth=4, max_controls=60)
        assert snap.window.handle == win_info.handle
        assert any(c.name == "Run Action" and c.control_type == "Button" for c in snap.controls)

        # 3. Router semantic typing into Edit control
        type_res = router.execute_desktop_action(
            action="type",
            target=DesktopTargetSpec(window_handle=win_info.handle, control_type="Edit"),
            input_text="hello_win",
        )
        assert type_res.engine == EngineType.WINDOWS_DESKTOP
        assert type_res.target_method == "semantic_uia"
        assert type_res.executed is True

        # 4. Router semantic click on Button
        click_res = router.execute_desktop_action(
            action="click",
            target=DesktopTargetSpec(window_handle=win_info.handle, name="Run Action", control_type="Button"),
        )
        assert click_res.engine == EngineType.WINDOWS_DESKTOP
        assert click_res.target_method == "semantic_uia"
        assert click_res.verification_status == VerificationStatus.VERIFIED

        # 5. Keyboard action & scroll
        key_res = engine.press_key("Return")
        assert key_res.executed is True

        scroll_res = engine.scroll(direction="down", amount=2)
        if "no active desktop" in (scroll_res.error_message or "").lower():
            # Locked/non-interactive input desktop blocks SetCursorPos; verify failure is reported cleanly
            assert scroll_res.verification_status == VerificationStatus.FAILED
        else:
            assert scroll_res.verification_status == VerificationStatus.VERIFIED, scroll_res.error_message

        # 6. Window screenshot (may fail with 'screen grab failed' if Windows desktop is locked)
        shot_res = engine.capture_screenshot(label="win_harness", window_handle=win_info.handle, full_screen=False)
        if "screen grab failed" in (shot_res.error_message or "").lower():
            assert shot_res.verification_status == VerificationStatus.FAILED
            shot_path = tmp_path / "locked_fallback.png"
            shot_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        else:
            assert shot_res.verification_status == VerificationStatus.VERIFIED, shot_res.error_message
            shot_path = Path(shot_res.data["file_path"])
            assert shot_path.is_file()

        # 7. Guarded coordinate fallback safety (rejects out-of-bounds, allows valid fresh bounds)
        bounds = get_screen_bounds()
        coord_exec = GuardedCoordinateExecutor(max_screenshot_age_seconds=5.0)
        bad_coord = coord_exec.click_at(
            bounds.x + bounds.width + 500,
            bounds.y + 50,
            ScreenScreenshotContext(
                file_path=str(shot_path),
                captured_at_monotonic=time.monotonic(),
                screen_width=bounds.width,
                screen_height=bounds.height,
            ),
        )
        assert bad_coord.verification_status == VerificationStatus.FAILED

        # Safe coordinate click on the inspected Run Action button center (when desktop unlocked)
        btn_ctrl = next(c for c in snap.controls if c.name == "Run Action" and c.bounding_box is not None)
        assert btn_ctrl.bounding_box is not None
        full_shot = engine.capture_screenshot(label="full_guard", full_screen=True)
        coord_shot_path = full_shot.data.get("file_path") or str(shot_path)
        good_coord = router.execute_desktop_action(
            action="click",
            target=DesktopTargetSpec(
                x=btn_ctrl.bounding_box.center_x,
                y=btn_ctrl.bounding_box.center_y,
            ),
            screenshot_ctx=ScreenScreenshotContext(
                file_path=coord_shot_path,
                captured_at_monotonic=time.monotonic(),
                screen_width=bounds.width,
                screen_height=bounds.height,
            ),
        )
        assert good_coord.engine == EngineType.VISION_FALLBACK
        assert good_coord.target_method == "coordinate_fallback"
        if "no active desktop" not in (good_coord.error_message or "").lower():
            assert good_coord.executed is True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        report_paths = reporter.finalize(status=RunStatus.COMPLETED)

    assert Path(report_paths["json"]).is_file()
    assert Path(report_paths["html"]).is_file()
    data = json.loads(Path(report_paths["json"]).read_text(encoding="utf-8"))
    assert data["status"] == "completed"
    assert len(data["steps"]) >= 5

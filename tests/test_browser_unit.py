"""Unit tests for browser discovery, launch config, engine verification, and CLI commands."""

import base64
from pathlib import Path
import socket
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
import pytest

from qa_bot.browser.discovery import BrowserExecutable, resolve_browser_executable
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import BrowserLaunchError, BrowserNotFoundError
from qa_bot.browser.launcher import (
    BrowserLaunchOptions,
    BrowserProcessManager,
    BrowserSessionInfo,
    BrowserSessionStore,
    find_free_port,
    is_port_available,
)
from qa_bot.browser.models import BoundingBox, ElementInfo
from qa_bot.cli.main import cli
from qa_bot.config.settings import BrowserConfig
from qa_bot.core.status import FailureCategory, VerificationStatus
from qa_bot.paths.manager import AppPaths


def test_browser_discovery_errors_and_explicit_path(tmp_path):
    # Unsupported channel
    with pytest.raises(BrowserNotFoundError, match="Unsupported browser channel"):
        resolve_browser_executable(channel="firefox")

    # Missing explicit executable
    with pytest.raises(BrowserNotFoundError, match="Configured browser executable not found"):
        resolve_browser_executable(executable_path=tmp_path / "missing_chrome.exe")

    # Valid explicit executable
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"fake")
    resolved = resolve_browser_executable(executable_path=fake_edge)
    assert resolved.channel == "edge"
    assert resolved.path == fake_edge.resolve()

    # No browsers installed
    with patch("qa_bot.browser.discovery.detect_installed_browsers", return_value=[]):
        with pytest.raises(BrowserNotFoundError, match="No supported Chromium browser"):
            resolve_browser_executable(channel="chrome")

    # Auto selection picks first detected
    fake_chrome = BrowserExecutable(channel="chrome", path=tmp_path / "chrome.exe")
    with patch("qa_bot.browser.discovery.detect_installed_browsers", return_value=[fake_chrome]):
        assert resolve_browser_executable(channel="auto") == fake_chrome


def test_launch_options_headed_by_default_and_port_handling(tmp_path):
    opts = BrowserLaunchOptions()
    assert opts.headless is False
    assert opts.cdp_port == 0

    free_port = find_free_port()
    assert free_port > 0
    assert is_port_available(free_port)

    # Occupy a port and verify BrowserProcessManager rejects busy configured port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        busy_port = srv.getsockname()[1]
        assert not is_port_available(busy_port)

        paths = AppPaths(base_dir=tmp_path / "data")
        paths.ensure_directories()
        mgr = BrowserProcessManager(paths)
        fake_exe = tmp_path / "chrome.exe"
        fake_exe.write_bytes(b"fake")

        with pytest.raises(BrowserLaunchError, match="already in use"):
            mgr.launch(BrowserLaunchOptions(executable_path=str(fake_exe), cdp_port=busy_port))


def test_session_store_save_load_clear(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "data")
    paths.ensure_directories()
    store = BrowserSessionStore(paths)

    assert store.load() is None

    info = BrowserSessionInfo(
        pid=12345,
        channel="chrome",
        executable_path="C:\\chrome.exe",
        port=9222,
        browser_ws_url="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "profile"),
        run_id="browser_20261130_120000_abcd1234",
    )
    store.save(info)
    loaded = store.load()
    assert loaded == info

    store.clear()
    assert store.load() is None


def _make_mocked_engine(tmp_path: Path) -> BrowserEngine:
    paths = AppPaths(base_dir=tmp_path / "data")
    paths.ensure_directories()
    engine = BrowserEngine(paths=paths, config=BrowserConfig())
    mock_client = MagicMock()
    mock_client.is_connected = True
    engine._client = mock_client
    return engine


def test_engine_click_verification_states(tmp_path):
    engine = _make_mocked_engine(tmp_path)

    # 1. Missing element -> FAILED
    with patch.object(engine, "find_elements", return_value=[]):
        res = engine.click(text="Missing")
        assert res.verification_status == VerificationStatus.FAILED
        assert res.failure_category == FailureCategory.TARGET_NOT_FOUND

    # 2. Hidden element -> FAILED
    hidden_el = ElementInfo(tag="button", text="Hidden", visible=False, enabled=True, selector="#h")
    with patch.object(engine, "find_elements", return_value=[hidden_el]):
        res = engine.click(selector="#h")
        assert res.verification_status == VerificationStatus.FAILED
        assert res.failure_category == FailureCategory.TARGET_NOT_VISIBLE

    # 3. Disabled element -> FAILED
    disabled_el = ElementInfo(tag="button", text="Save", visible=True, enabled=False, selector="#d")
    with patch.object(engine, "find_elements", return_value=[disabled_el]):
        res = engine.click(selector="#d")
        assert res.verification_status == VerificationStatus.FAILED
        assert res.failure_category == FailureCategory.CLICK_INPUT_FAILED

    # 4. Ambiguous visible elements -> UNCERTAIN
    el1 = ElementInfo(tag="button", text="Submit", visible=True, enabled=True, selector="#b1")
    el2 = ElementInfo(tag="button", text="Submit", visible=True, enabled=True, selector="#b2")
    with patch.object(engine, "find_elements", return_value=[el1, el2]):
        res = engine.click(text="Submit")
        assert res.verification_status == VerificationStatus.UNCERTAIN

    # 5. Click dispatched with no observable DOM/URL change -> UNCERTAIN
    valid_el = ElementInfo(
        tag="button",
        text="Noop",
        visible=True,
        enabled=True,
        selector="#noop",
        bounding_box=BoundingBox(x=10, y=10, width=100, height=30),
    )
    with patch.object(engine, "find_elements", return_value=[valid_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=valid_el), \
         patch.object(engine, "_get_page_state", return_value={"url": "https://a.test", "htmlLength": 100, "activeTag": "body"}):
        res = engine.click(selector="#noop")
        assert res.dispatched is True
        assert res.executed is True
        assert res.verification_status == VerificationStatus.UNCERTAIN

    # 6. Click causes DOM change -> VERIFIED
    with patch.object(engine, "find_elements", return_value=[valid_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=valid_el), \
         patch.object(
             engine,
             "_get_page_state",
             side_effect=[
                 {"url": "https://a.test", "htmlLength": 100, "activeTag": "body"},
                 {"url": "https://a.test", "htmlLength": 150, "activeTag": "button"},
             ],
         ):
        res = engine.click(selector="#noop")
        assert res.verification_status == VerificationStatus.VERIFIED


def test_engine_type_verification_and_screenshot(tmp_path):
    engine = _make_mocked_engine(tmp_path)
    input_el = ElementInfo(
        tag="input",
        visible=True,
        enabled=True,
        editable=True,
        selector="#email",
        bounding_box=BoundingBox(x=10, y=20, width=200, height=30),
    )

    # Read-back mismatch -> FAILED
    with patch.object(engine, "find_elements", return_value=[input_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=input_el), \
         patch.object(engine, "_get_page_state", return_value={"url": "https://a.test"}), \
         patch.object(engine, "_evaluate", side_effect=[None, "wrong@value"]):
        res = engine.type_text("user@example.com", selector="#email")
        assert res.verification_status == VerificationStatus.FAILED
        assert res.failure_category == FailureCategory.VERIFICATION_FAILURE

    # Screenshot saved locally -> VERIFIED
    fake_png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake_png_bytes").decode("ascii")
    engine._client.send_command.return_value = {"data": fake_png}
    shot_res = engine.capture_screenshot(label="unit_test", full_page=True)
    assert shot_res.verification_status == VerificationStatus.VERIFIED
    assert len(shot_res.evidence) == 1
    assert Path(shot_res.evidence[0].file_path).is_file()

    # Empty screenshot response -> FAILED
    engine._client.send_command.return_value = {}
    bad_shot = engine.capture_screenshot(label="empty")
    assert bad_shot.verification_status == VerificationStatus.FAILED


def test_cli_browser_group_and_validation(tmp_path):
    runner = CliRunner()

    help_res = runner.invoke(cli, ["browser", "--help"])
    assert help_res.exit_code == 0
    for sub in ("open", "inspect", "click", "type", "key", "hover", "scroll", "screenshot", "close"):
        assert sub in help_res.output

    # Missing target on click
    click_err = runner.invoke(cli, ["browser", "click"])
    assert click_err.exit_code != 0
    assert "Provide at least one of --selector, --text, or --role" in click_err.output

    # Close when no active session
    close_res = runner.invoke(cli, ["--data-dir", str(tmp_path / "qa_data"), "browser", "close"])
    assert close_res.exit_code == 0
    assert "No active QA Bot browser session found" in close_res.output


def test_engine_hover_verification_states(tmp_path):
    engine = _make_mocked_engine(tmp_path)
    hover_el = ElementInfo(
        tag="div",
        text="Hover Target",
        visible=True,
        enabled=True,
        selector="#hover-box",
        bounding_box=BoundingBox(x=20, y=40, width=160, height=40),
    )
    base_meta = {"bg": "rgb(238, 238, 238)", "color": "rgb(0, 0, 0)", "opacity": "1", "transform": "none", "attrs": "id=hover-box"}

    # 1. Hidden element -> FAILED
    hidden_el = ElementInfo(tag="div", text="Hidden", visible=False, enabled=True, selector="#h")
    with patch.object(engine, "find_elements", return_value=[hidden_el]):
        res = engine.hover(selector="#h")
        assert res.verification_status == VerificationStatus.FAILED
        assert res.failure_category == FailureCategory.TARGET_NOT_VISIBLE

    # 2. Verified via :hover active or computed style change
    after_hovered_meta = {**base_meta, "hovered": True, "bg": "rgb(204, 229, 255)"}
    with patch.object(engine, "find_elements", return_value=[hover_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=hover_el), \
         patch.object(engine, "_get_page_state", return_value={"url": "https://a.test", "htmlLength": 100}), \
         patch.object(engine, "_evaluate", side_effect=[base_meta, after_hovered_meta]):
        res = engine.hover(selector="#hover-box")
        assert res.dispatched is True
        assert res.executed is True
        assert res.verification_status == VerificationStatus.VERIFIED
        # Verify mouseMoved was sent to center coordinates (20 + 80 = 100, 40 + 20 = 60)
        mouse_calls = [
            c for c in engine._client.send_command.call_args_list
            if c.args[0] == "Input.dispatchMouseEvent"
        ]
        assert any(c.args[1]["x"] == 100.0 and c.args[1]["y"] == 60.0 for c in mouse_calls)

    # 3. Unobservable outcome (no :hover, no style/attr/DOM change) -> UNCERTAIN
    engine._client.send_command.reset_mock()
    no_change_meta = {**base_meta, "hovered": False}
    monotonic_ticks = iter([0.0, 0.0, 0.2, 0.4, 0.6])
    with patch.object(engine, "find_elements", return_value=[hover_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=hover_el), \
         patch.object(engine, "_get_page_state", return_value={"url": "https://a.test", "htmlLength": 100}), \
         patch.object(engine, "_evaluate", side_effect=[base_meta, no_change_meta, no_change_meta, no_change_meta]), \
         patch("qa_bot.browser.engine.time.monotonic", side_effect=lambda: next(monotonic_ticks, 1.0)), \
         patch("qa_bot.browser.engine.time.sleep"):
        res = engine.hover(selector="#hover-box")
        assert res.dispatched is True
        assert res.executed is True
        assert res.verification_status == VerificationStatus.UNCERTAIN


def test_engine_target_selection_and_reconnect_handling(tmp_path):
    from qa_bot.browser.exceptions import CDPConnectionError
    from qa_bot.browser.models import BrowserTarget

    paths = AppPaths(base_dir=tmp_path / "data")
    paths.ensure_directories()
    engine = BrowserEngine(paths=paths, config=BrowserConfig())

    # 1. Target selection prefers non-internal pages, then matching _last_url / _active_target_id
    targets = [
        BrowserTarget(target_id="T_CHROME", target_type="page", url="chrome://new-tab-page/", ws_url="ws://127.0.0.1:9222/1"),
        BrowserTarget(target_id="T_WEB", target_type="page", url="https://example.com/", ws_url="ws://127.0.0.1:9222/2"),
    ]
    assert engine._select_page_target(targets).target_id == "T_WEB"

    engine._active_target_id = "T_WEB"
    assert engine._select_page_target(targets).target_id == "T_WEB"

    # 2. Reconnects transparently if _session_info PID is alive and client dropped
    engine._session_info = BrowserSessionInfo(
        pid=99999,
        channel="chrome",
        executable_path="C:\\chrome.exe",
        port=9222,
        browser_ws_url="ws://127.0.0.1:9222/devtools/browser/1",
        user_data_dir=str(tmp_path / "profile"),
        run_id="browser_test_run",
    )
    mock_reconnected_client = MagicMock()
    mock_reconnected_client.is_connected = True

    def fake_connect(port):
        engine._client = mock_reconnected_client

    with patch("qa_bot.browser.engine.is_process_running", return_value=True), \
         patch.object(engine, "_connect_to_first_page", side_effect=fake_connect) as mock_conn:
        client = engine._ensure_client()
        assert client is mock_reconnected_client
        mock_conn.assert_called_once_with(9222)

    # 3. Raises CDPConnectionError when process is dead
    engine._client = None
    with patch("qa_bot.browser.engine.is_process_running", return_value=False):
        with pytest.raises(CDPConnectionError, match="Not connected to any active browser page"):
            engine._ensure_client()

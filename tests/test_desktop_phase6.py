"""Comprehensive unit tests for Phase 6 Windows Desktop Automation and Hybrid Engine Router."""

import json
from pathlib import Path
import time
from unittest.mock import MagicMock

from click.testing import CliRunner
import pytest

from qa_bot.ai.models import TargetSpec
from qa_bot.ai.provider import OpenRouterProvider
from qa_bot.cli.main import cli
from qa_bot.config.settings import DesktopConfig, SafetyConfig
from qa_bot.core.status import EngineType, RunStatus, VerificationStatus
from qa_bot.desktop.agent import DesktopProposedAction, DesktopTaskAgent
from qa_bot.desktop.coordinates import GuardedCoordinateExecutor
from qa_bot.desktop.engine import DesktopEngineInterface
from qa_bot.desktop.exceptions import (
    CoordinateSafetyError,
    DesktopDependencyError,
    OCRUnavailableError,
    UnsupportedPlatformError,
)
from qa_bot.desktop.models import (
    DesktopActionResult,
    DesktopBoundingBox,
    DesktopControl,
    DesktopSnapshot,
    DesktopTargetSpec,
    OCRMatch,
    OCRResult,
    ScreenScreenshotContext,
    WindowInfo,
)
from qa_bot.desktop.ocr import OCRProvider, TesseractOCRProvider
from qa_bot.desktop.platform import check_windows_support
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter


def test_platform_detection_non_windows_and_missing_dependency(monkeypatch):
    monkeypatch.setattr("qa_bot.desktop.platform.sys.platform", "linux")
    with pytest.raises(UnsupportedPlatformError, match="only supported on Windows"):
        check_windows_support()

    monkeypatch.setattr("qa_bot.desktop.platform.sys.platform", "win32")
    monkeypatch.setattr("qa_bot.desktop.platform.importlib.util.find_spec", lambda name: None)
    with pytest.raises(DesktopDependencyError, match="pywinauto"):
        check_windows_support(require_pywinauto=True)


def test_hybrid_router_priorities_and_event_logging(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("hybrid://test")

    mock_browser = MagicMock()
    mock_browser.is_connected = True
    mock_desktop = MagicMock(spec=DesktopEngineInterface)
    mock_ocr = MagicMock(spec=OCRProvider)
    mock_ocr.is_available.return_value = True

    router = HybridEngineRouter(
        browser_engine=mock_browser,
        desktop_engine=mock_desktop,
        ocr_provider=mock_ocr,
        desktop_config=DesktopConfig(ocr_enabled=True, coordinate_fallback_enabled=True),
        reporter=rep,
    )

    # 1. Browser CDP selected for browser context/target
    d_browser = router.decide_route(
        action="click",
        context_mode="auto",
        browser_target=TargetSpec(selector="#submit"),
    )
    assert d_browser.allowed is True
    assert d_browser.selected_engine == EngineType.CDP_BROWSER
    assert d_browser.target_method == "semantic_dom"

    # 2. Windows UIA selected when semantic desktop locator is provided (never coordinates)
    d_uia = router.decide_route(
        action="click",
        context_mode="desktop",
        desktop_target=DesktopTargetSpec(name="Save", automation_id="btnSave", x=100, y=200),
    )
    assert d_uia.allowed is True
    assert d_uia.selected_engine == EngineType.WINDOWS_DESKTOP
    assert d_uia.target_method == "semantic_uia"

    # 3. Ambiguous target refused without coordinate fallback
    d_ambig = router.decide_route(
        action="click",
        context_mode="desktop",
        desktop_target=DesktopTargetSpec(x=100, y=200),
        target_ambiguous=True,
    )
    assert d_ambig.allowed is False
    assert d_ambig.selected_engine == EngineType.NONE

    # 4. OCR selected when semantic unavailable and non-consequential
    d_ocr = router.decide_route(
        action="click",
        context_mode="desktop",
        desktop_target=DesktopTargetSpec(ocr_text="Continue"),
        is_consequential=False,
    )
    assert d_ocr.allowed is True
    assert d_ocr.selected_engine == EngineType.VISION_FALLBACK
    assert d_ocr.target_method == "ocr_vision"

    # 5. OCR refuses consequential actions
    d_ocr_conseq = router.decide_route(
        action="click",
        context_mode="desktop",
        desktop_target=DesktopTargetSpec(ocr_text="Delete Account"),
        is_consequential=True,
    )
    assert d_ocr_conseq.allowed is False
    assert d_ocr_conseq.requires_approval is True

    # 6. Coordinate fallback selected only when semantic & OCR unavailable and non-consequential
    d_coord = router.decide_route(
        action="click",
        context_mode="desktop",
        desktop_target=DesktopTargetSpec(x=320, y=240),
        is_consequential=False,
    )
    assert d_coord.allowed is True
    assert d_coord.selected_engine == EngineType.VISION_FALLBACK
    assert d_coord.target_method == "coordinate_fallback"

    # Routing decisions were recorded in run events
    router_events = [e for e in rep.record.events if "Router selected" in (e.message or "")]
    assert len(router_events) == 6
    assert router_events[1].payload["selected_engine"] == "windows_desktop"


def test_coordinate_safety_bounds_staleness_and_foreground_checks(tmp_path):
    shot = tmp_path / "fresh.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    now = {"t": 100.0}
    fg = {"hwnd": 42}

    executor = GuardedCoordinateExecutor(
        max_screenshot_age_seconds=5.0,
        bounds_provider=lambda: DesktopBoundingBox(x=0, y=0, width=1920, height=1080),
        foreground_handle_provider=lambda: fg["hwnd"],
        clock=lambda: now["t"],
    )

    valid_ctx = ScreenScreenshotContext(
        file_path=str(shot),
        captured_at_monotonic=98.0,
        screen_width=1920,
        screen_height=1080,
        window_handle=42,
        window_title="App",
    )

    # Valid coordinates pass
    bounds = executor.validate_coordinate_target(500, 300, valid_ctx)
    assert bounds.width == 1920

    # Missing screenshot rejected
    with pytest.raises(CoordinateSafetyError, match="fresh screenshot"):
        executor.validate_coordinate_target(500, 300, None)

    # Stale screenshot rejected
    now["t"] = 106.0
    with pytest.raises(CoordinateSafetyError, match="stale"):
        executor.validate_coordinate_target(500, 300, valid_ctx)
    now["t"] = 100.0

    # Out-of-bounds rejected
    with pytest.raises(CoordinateSafetyError, match="outside current screen bounds"):
        executor.validate_coordinate_target(2500, 300, valid_ctx)

    # Changed screen resolution rejected
    mismatch_ctx = valid_ctx.model_copy(update={"screen_width": 1280})
    with pytest.raises(CoordinateSafetyError, match="screen dimensions changed"):
        executor.validate_coordinate_target(500, 300, mismatch_ctx)

    # Changed foreground window rejected
    fg["hwnd"] = 99
    with pytest.raises(CoordinateSafetyError, match="foreground window changed"):
        executor.validate_coordinate_target(500, 300, valid_ctx)


def test_ocr_provider_missing_binary_and_confidence_filtering(tmp_path, monkeypatch):
    provider = TesseractOCRProvider()
    monkeypatch.setattr("qa_bot.desktop.ocr.detect_tesseract_binary", lambda _p: None)
    assert provider.is_available() is False
    with pytest.raises(OCRUnavailableError, match="Tesseract-OCR binary not found"):
        provider.extract_text(tmp_path / "missing.png")

    class _FakeOCR(OCRProvider):
        def is_available(self) -> bool:
            return True

        def unavailable_reason(self):
            return None

        def extract_text(self, screenshot_path) -> OCRResult:
            return OCRResult(
                screenshot_path=str(screenshot_path),
                image_width=800,
                image_height=600,
                full_text="Submit Cancel",
                matches=[
                    OCRMatch(
                        text="Submit",
                        confidence=45.0,
                        bounding_box=DesktopBoundingBox(x=10, y=10, width=50, height=20),
                    ),
                    OCRMatch(
                        text="Submit",
                        confidence=88.0,
                        bounding_box=DesktopBoundingBox(x=100, y=10, width=50, height=20),
                    ),
                ],
            )

    fake_ocr = _FakeOCR()
    hits = fake_ocr.find_text_targets("dummy.png", "Submit", min_confidence=60.0)
    assert len(hits) == 1
    assert hits[0].confidence == 88.0


def test_desktop_task_agent_bounded_loop_approval_and_reporting(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    fake_desktop = MagicMock(spec=DesktopEngineInterface)
    fake_desktop.select_window.return_value = WindowInfo(handle=101, title="TestApp", process_id=555)
    fake_desktop.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=101, title="TestApp", process_id=555),
        controls=[
            DesktopControl(control_type="Button", name="Run Check", automation_id="btnRun", visible=True, enabled=True),
            DesktopControl(control_type="Button", name="Delete Data", automation_id="btnDel", visible=True, enabled=True),
        ],
    )
    fake_desktop.click.return_value = DesktopActionResult(
        action="click",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="TestApp",
        window_handle=101,
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Clicked Run Check.",
    )

    router = HybridEngineRouter(desktop_engine=fake_desktop, reporter=rep)

    # 1. Valid semantic click followed by finish
    provider = MagicMock(spec=OpenRouterProvider)
    provider.complete_json.side_effect = [
        json.dumps(
            {
                "action": "click",
                "reasoning": "Click Run Check button",
                "target": {"name": "Run Check", "automation_id": "btnRun"},
            }
        ),
        json.dumps(
            {
                "action": "finish",
                "reasoning": "Verified check ran",
                "goal_completed": True,
                "completion_summary": "Run Check succeeded.",
            }
        ),
    ]
    agent = DesktopTaskAgent(
        desktop_engine=fake_desktop,
        router=router,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=True),
        reporter=rep,
    )
    res = agent.run(goal="Click Run Check", window_title="TestApp")
    assert res.status == RunStatus.COMPLETED, res.summary
    assert res.goal_achieved is True
    assert res.steps_executed == 1
    assert Path(res.report_paths["json"]).is_file()
    assert Path(res.report_paths["html"]).is_file()

    # 2. Disallowed arbitrary shell action rejected by DesktopProposedAction schema
    with pytest.raises(Exception):
        DesktopProposedAction.model_validate({"action": "powershell", "reasoning": "bad"})

    # 3. Consequential action denied when approval_callback returns False
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    router2 = HybridEngineRouter(desktop_engine=fake_desktop, reporter=rep2)
    provider2 = MagicMock(spec=OpenRouterProvider)
    provider2.complete_json.return_value = json.dumps(
        {
            "action": "click",
            "reasoning": "Delete Data",
            "target": {"name": "Delete Data", "automation_id": "btnDel"},
            "is_consequential": True,
        }
    )
    agent2 = DesktopTaskAgent(
        desktop_engine=fake_desktop,
        router=router2,
        provider=provider2,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=True),
        reporter=rep2,
        approval_callback=lambda _a, _t: False,
    )
    res2 = agent2.run(goal="Delete data", window_title="TestApp")
    assert res2.status == RunStatus.FAILED
    assert "denied by user approval policy" in res2.summary


def test_cli_desktop_help_and_validation(tmp_path):
    runner = CliRunner()
    res = runner.invoke(cli, ["--data-dir", str(tmp_path), "desktop", "--help"])
    assert res.exit_code == 0
    for sub in ("windows", "inspect", "screenshot", "test"):
        assert sub in res.output

    # inspect without --window-title or --handle fails cleanly
    res_bad = runner.invoke(cli, ["--data-dir", str(tmp_path), "desktop", "inspect"])
    assert res_bad.exit_code != 0
    assert "Provide --window-title or --handle" in res_bad.output

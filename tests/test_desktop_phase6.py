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


def test_notepad_like_typing_observation_replan_and_readback_verification(tmp_path):
    from qa_bot.core.status import FailureCategory

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    # Simulate a Notepad-like window with a Document/Edit text editor at depth 5
    editor_ctrl = DesktopControl(
        control_type="Document",
        name="Text Editor",
        automation_id="NotepadTextBox",
        class_name="RichEditD2DPT",
        role="Document",
        visible=True,
        enabled=True,
        focusable=True,
        depth=5,
        bounding_box=DesktopBoundingBox(x=10, y=60, width=800, height=500),
    )
    fake_desktop = MagicMock(spec=DesktopEngineInterface)
    fake_desktop.select_window.return_value = WindowInfo(
        handle=202,
        title="Untitled - Notepad",
        process_id=888,
        process_name="Notepad.exe",
    )
    fake_desktop.focus_window.return_value = DesktopActionResult(
        action="focus_window",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="window_title",
        dispatched=True,
        executed=True,
        window_title="Untitled - Notepad",
        window_handle=202,
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Window 'Untitled - Notepad' focused.",
    )
    fake_desktop.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=202, title="Untitled - Notepad", process_id=888, process_name="Notepad.exe"),
        controls=[
            DesktopControl(control_type="MenuBar", name="Application", depth=2, visible=True, enabled=True),
            editor_ctrl,
        ],
    )
    fake_desktop.type_text.return_value = DesktopActionResult(
        action="type",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="Untitled - Notepad",
        window_handle=202,
        control=editor_ctrl.model_copy(update={"value": "Hello QA Bot"}),
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Entered text into 'Text Editor' and verified state.",
    )

    router = HybridEngineRouter(desktop_engine=fake_desktop, reporter=rep)
    captured_prompts = []

    def fake_complete(sys_p, usr_p):
        captured_prompts.append(usr_p)
        if len(captured_prompts) == 1:
            # First attempt: model forgets target on `type` -> bounded replan must trigger
            return json.dumps(
                {
                    "action": "type",
                    "reasoning": "Type greeting into editor",
                    "target": None,
                    "input_text": "Hello QA Bot",
                }
            )
        if len(captured_prompts) == 2:
            # Replan: model supplies actual semantic target from text_input_controls / controls
            return json.dumps(
                {
                    "action": "type",
                    "reasoning": "Type greeting into NotepadTextBox Document control",
                    "target": {"automation_id": "NotepadTextBox", "control_type": "Document"},
                    "input_text": "Hello QA Bot",
                }
            )
        return json.dumps(
            {
                "action": "finish",
                "reasoning": "Text entered and verified in Text Editor",
                "goal_completed": True,
                "completion_summary": "Typed 'Hello QA Bot' into Text Editor.",
            }
        )

    provider = MagicMock(spec=OpenRouterProvider)
    provider.complete_json.side_effect = fake_complete

    agent = DesktopTaskAgent(
        desktop_engine=fake_desktop,
        router=router,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=True),
        reporter=rep,
    )
    res = agent.run(goal="Type Hello QA Bot into the text editor", window_title="Untitled - Notepad")

    assert res.status == RunStatus.COMPLETED
    assert res.goal_achieved is True
    assert res.steps_executed == 1
    # Verify observation included deeper controls & text_input_controls
    fake_desktop.inspect_window.assert_called_with(
        title="Untitled - Notepad",
        handle=202,
        max_depth=7,
        max_controls=150,
    )
    assert '"text_input_controls"' in captured_prompts[0]
    assert "NotepadTextBox" in captured_prompts[0]
    assert "PREVIOUS RESPONSE FAILED SCHEMA VALIDATION" in captured_prompts[1]

    # Verify type_text was called with semantic target and entered text verified
    fake_desktop.type_text.assert_called_once()
    assert fake_desktop.type_text.call_args.args[0] == "Hello QA Bot"
    assert fake_desktop.type_text.call_args.args[1].automation_id == "NotepadTextBox"

    # Verify window-level focus_window still works cleanly
    focus_res = router.execute_desktop_action(
        action="focus_window",
        target=DesktopTargetSpec(window_title="Untitled - Notepad"),
    )
    assert focus_res.verification_status == VerificationStatus.VERIFIED

    # Rejection of `type` without semantic target after bounded replan fails cleanly
    with pytest.raises(ValueError, match="semantic desktop target"):
        DesktopProposedAction.model_validate(
            {"action": "type", "reasoning": "Missing target", "target": None, "input_text": "Hello"}
        )

    rep_bad = RunReporter(paths=paths, emit_terminal=False)
    provider_bad = MagicMock(spec=OpenRouterProvider)
    provider_bad.complete_json.return_value = json.dumps(
        {"action": "type", "reasoning": "Still missing target", "target": None, "input_text": "Hello"}
    )
    agent_bad = DesktopTaskAgent(
        desktop_engine=fake_desktop,
        router=HybridEngineRouter(desktop_engine=fake_desktop, reporter=rep_bad),
        provider=provider_bad,
        safety=SafetyConfig(max_steps_per_run=3),
        reporter=rep_bad,
    )
    res_bad_agent = agent_bad.run(goal="Type Hello", window_title="Untitled - Notepad")
    assert res_bad_agent.status == RunStatus.FAILED
    assert "semantic control target" in res_bad_agent.summary

    # Missing/ambiguous text-entry control returns clear TARGET_NOT_FOUND failure
    fake_desktop.type_text.return_value = DesktopActionResult(
        action="type",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=False,
        executed=False,
        verification_status=VerificationStatus.FAILED,
        verification_notes="Target input control not found.",
        error_message="Ambiguous desktop control match: found 2 controls for control_type='Edit'.",
        failure_category=FailureCategory.TARGET_NOT_FOUND,
    )
    ambig_res = router.execute_desktop_action(
        action="type",
        target=DesktopTargetSpec(window_title="Untitled - Notepad", control_type="Edit"),
        input_text="Hello",
    )
    assert ambig_res.verification_status == VerificationStatus.FAILED
    assert ambig_res.failure_category == FailureCategory.TARGET_NOT_FOUND
    assert "Ambiguous" in (ambig_res.error_message or "")


def test_exact_text_verification_distinguishes_exact_partial_and_mismatch(tmp_path):
    from qa_bot.core.status import FailureCategory
    from qa_bot.desktop.engine import WindowsDesktopEngine

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("win://notepad")

    eng = WindowsDesktopEngine(paths=paths, config=DesktopConfig(action_delay_ms=0), reporter=rep)

    def _make_ctrl(readback_val):
        ctrl = MagicMock()
        ctrl.is_visible.return_value = True
        ctrl.is_enabled.return_value = True
        ctrl.has_keyboard_focus.return_value = True  # Focus alone must NEVER fake VERIFIED
        ctrl.get_value.return_value = readback_val
        ctrl.element_info.control_type = "Document"
        ctrl.element_info.name = "Text editor"
        ctrl.element_info.automation_id = "NotepadTextBox"
        ctrl.element_info.class_name = "RichEditD2DPT"
        ctrl.element_info.handle = 123
        ctrl.rectangle.return_value = None
        return ctrl

    win_info = WindowInfo(handle=202, title="Untitled - Notepad", process_id=888)

    # 1. Exact match (with trailing \r\n from UIA TextPattern) -> VERIFIED
    eng._resolve_single_control = lambda **kw: (_make_ctrl("Hello QA Bot\r\n"), DesktopControl(control_type="Document", name="Text editor", visible=True, enabled=True), win_info)
    res_exact = eng.type_text("Hello QA Bot", DesktopTargetSpec(name="Text editor", control_type="Document"))
    assert res_exact.verification_status == VerificationStatus.VERIFIED

    # 2. Mismatch ("Hello tttttt" despite has_keyboard_focus=True) -> FAILED
    eng._resolve_single_control = lambda **kw: (_make_ctrl("Hello tttttt"), DesktopControl(control_type="Document", name="Text editor", visible=True, enabled=True), win_info)
    res_mismatch = eng.type_text("Hello QA Bot", DesktopTargetSpec(name="Text editor", control_type="Document"))
    assert res_mismatch.verification_status == VerificationStatus.FAILED
    assert res_mismatch.failure_category == FailureCategory.VERIFICATION_FAILURE

    # 3. Partial / appended match -> UNCERTAIN (not VERIFIED)
    eng._resolve_single_control = lambda **kw: (_make_ctrl("Old text Hello QA Bot"), DesktopControl(control_type="Document", name="Text editor", visible=True, enabled=True), win_info)
    res_partial = eng.type_text("Hello QA Bot", DesktopTargetSpec(name="Text editor", control_type="Document"))
    assert res_partial.verification_status == VerificationStatus.UNCERTAIN


def test_agent_stops_when_exact_text_already_present_or_ctrl_a_uncertain_or_no_progress(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    editor_ctrl = DesktopControl(
        control_type="Document",
        name="Text editor",
        automation_id="NotepadTextBox",
        visible=True,
        enabled=True,
        value="Hello QA Bot",
    )

    # 1. Existing matching string causes agent to finish immediately without typing or calling AI/approval
    rep1 = RunReporter(paths=paths, emit_terminal=False)
    fake_desktop1 = MagicMock(spec=DesktopEngineInterface)
    fake_desktop1.select_window.return_value = WindowInfo(handle=202, title="qa-bot-test.txt - Notepad")
    fake_desktop1.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=202, title="qa-bot-test.txt - Notepad"),
        controls=[editor_ctrl],
    )
    provider1 = MagicMock(spec=OpenRouterProvider)
    approval1 = MagicMock(return_value=True)
    agent1 = DesktopTaskAgent(
        desktop_engine=fake_desktop1,
        router=HybridEngineRouter(desktop_engine=fake_desktop1, reporter=rep1),
        provider=provider1,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=True),
        reporter=rep1,
        approval_callback=approval1,
    )
    res1 = agent1.run(
        goal="Type Hello QA Bot into the text editor and verify that the text was entered correctly",
        window_title="qa-bot-test.txt - Notepad",
    )
    assert res1.status == RunStatus.COMPLETED
    assert res1.goal_achieved is True
    assert fake_desktop1.type_text.call_count == 0
    assert provider1.complete_json.call_count == 0
    assert approval1.call_count == 0

    # 2. Ctrl+A returning UNCERTAIN blocks blind replacement typing when existing text differs
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    fake_desktop2 = MagicMock(spec=DesktopEngineInterface)
    fake_desktop2.select_window.return_value = WindowInfo(handle=202, title="qa-bot-test.txt - Notepad")
    fake_desktop2.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=202, title="qa-bot-test.txt - Notepad"),
        controls=[editor_ctrl.model_copy(update={"value": "Hello tttttt"})],
    )
    fake_desktop2.press_key.return_value = DesktopActionResult(
        action="key",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        verification_status=VerificationStatus.UNCERTAIN,
        verification_notes="Selection could not be verified.",
    )
    provider2 = MagicMock(spec=OpenRouterProvider)
    provider2.complete_json.side_effect = [
        json.dumps({"action": "key", "reasoning": "Select all", "key": "Ctrl+A"}),
        json.dumps(
            {
                "action": "type",
                "reasoning": "Replace text",
                "target": {"name": "Text editor", "control_type": "Document"},
                "input_text": "Hello QA Bot",
            }
        ),
    ]
    agent2 = DesktopTaskAgent(
        desktop_engine=fake_desktop2,
        router=HybridEngineRouter(desktop_engine=fake_desktop2, reporter=rep2),
        provider=provider2,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=True),
        reporter=rep2,
    )
    res2 = agent2.run(goal="Type Hello QA Bot into the text editor", window_title="qa-bot-test.txt - Notepad")
    assert res2.status == RunStatus.FAILED
    assert "selection" in res2.summary.lower()
    assert fake_desktop2.type_text.call_count == 0

    # 3. Repeated identical failing actions terminate safely instead of looping
    rep3 = RunReporter(paths=paths, emit_terminal=False)
    fake_desktop3 = MagicMock(spec=DesktopEngineInterface)
    fake_desktop3.select_window.return_value = WindowInfo(handle=202, title="qa-bot-test.txt - Notepad")
    fake_desktop3.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=202, title="qa-bot-test.txt - Notepad"),
        controls=[editor_ctrl.model_copy(update={"value": ""})],
    )
    fake_desktop3.click.return_value = DesktopActionResult(
        action="click",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        verification_status=VerificationStatus.UNCERTAIN,
        verification_notes="No UI change.",
    )
    provider3 = MagicMock(spec=OpenRouterProvider)
    provider3.complete_json.return_value = json.dumps(
        {
            "action": "click",
            "reasoning": "Click editor",
            "target": {"name": "Text editor", "control_type": "Document"},
        }
    )
    agent3 = DesktopTaskAgent(
        desktop_engine=fake_desktop3,
        router=HybridEngineRouter(desktop_engine=fake_desktop3, reporter=rep3),
        provider=provider3,
        safety=SafetyConfig(max_steps_per_run=10, require_approval=True),
        reporter=rep3,
    )
    res3 = agent3.run(goal="Click Text editor", window_title="qa-bot-test.txt - Notepad")
    assert res3.status == RunStatus.FAILED
    assert "repeated identical action" in res3.summary.lower()
    assert res3.steps_executed == 2


def test_resolve_single_control_finds_depth_7_and_8_controls(tmp_path) -> None:
    """_resolve_single_control must reach at least as deep as _observe (depth 7+)."""
    from types import SimpleNamespace
    from qa_bot.desktop.engine import WindowsDesktopEngine

    class _FakeWrapper:
        def __init__(self, name: str, ctrl_type: str, children: list | None = None, handle: int = 1):
            self._name = name
            self._children = children or []
            self.handle = handle
            self.element_info = SimpleNamespace(
                control_type=ctrl_type,
                name=name,
                automation_id=None,
                class_name="FakeClass",
                framework_id="UIA",
                process_id=1234,
                is_keyboard_focusable=True,
                handle=handle,
            )

        def children(self):
            return self._children

        def window_text(self):
            return self._name

        def friendly_class_name(self):
            return self.element_info.control_type

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def has_keyboard_focus(self):
            return False

        def rectangle(self):
            return SimpleNamespace(left=10, top=10, right=110, bottom=60)

    leaf_d8 = _FakeWrapper("Deep Target D8", "Button", handle=800)
    leaf_d7 = _FakeWrapper("Blank workbook", "ListItem", children=[leaf_d8], handle=700)
    node = leaf_d7
    for lvl in range(6, 0, -1):
        node = _FakeWrapper(f"Container_{lvl}", "Pane", children=[node], handle=lvl)
    root_win = _FakeWrapper("App Window", "Window", children=[node], handle=9999)

    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = WindowsDesktopEngine(paths=paths)
    eng._resolve_window_wrapper = lambda title=None, handle=None, process_id=None: (  # type: ignore[method-assign]
        root_win,
        WindowInfo(handle=9999, title="App Window", visible=True, enabled=True),
    )

    _, ctrl_d7, _ = eng._resolve_single_control(name="Blank workbook", control_type="ListItem", window_title="App Window")
    assert ctrl_d7.name == "Blank workbook"
    assert ctrl_d7.depth == 7

    _, ctrl_d8, _ = eng._resolve_single_control(name="Deep Target D8", control_type="Button", window_title="App Window")
    assert ctrl_d8.name == "Deep Target D8"
    assert ctrl_d8.depth == 8


def test_desktop_engine_auto_captures_and_registers_step_screenshots(tmp_path, monkeypatch) -> None:
    """WindowsDesktopEngine with auto_screenshots=True captures and registers step evidence."""
    from PIL import Image
    from qa_bot.desktop.engine import WindowsDesktopEngine

    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    rep = RunReporter(paths=paths, run_id="desktop_shot_test", emit_terminal=False)
    rep.start_run(initial_url="Calculator")

    monkeypatch.setattr("qa_bot.desktop.engine.check_windows_support", lambda require_pywinauto=False: None)
    monkeypatch.setattr(
        "qa_bot.desktop.engine.capture_pil_screenshot",
        lambda bbox=None: Image.new("RGB", (320, 240), color=(30, 40, 50)),
    )

    eng = WindowsDesktopEngine(paths=paths, run_id=rep.run_id, reporter=rep, auto_screenshots=True)
    eng._resolve_window_wrapper = lambda title=None, handle=None, process_id=None: (  # type: ignore[method-assign]
        None,
        WindowInfo(
            handle=555,
            title="Calculator",
            visible=True,
            enabled=True,
            bounding_box=DesktopBoundingBox(x=0, y=0, width=320, height=240),
        ),
    )

    res = DesktopActionResult(
        action="click",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="Calculator",
        window_handle=555,
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Clicked 'Five'.",
    )
    eng._record_step("click", "name=Five", res, 0.0)

    assert len(rep.record.steps) == 1
    assert rep.record.steps[0].action == "click"
    assert len(rep.record.steps[0].screenshot_references) == 1
    assert rep.record.steps[0].screenshot_references[0].startswith("screenshots/")
    assert len(rep.record.screenshots) == 1
    assert (paths.get_run_dir(rep.run_id) / rep.record.steps[0].screenshot_references[0]).is_file()

    # auto_screenshots=False skips automatic capture
    rep_off = RunReporter(paths=paths, run_id="desktop_shot_off", emit_terminal=False)
    rep_off.start_run(initial_url="Calculator")
    eng_off = WindowsDesktopEngine(paths=paths, run_id=rep_off.run_id, reporter=rep_off, auto_screenshots=False)
    res_off = DesktopActionResult(
        action="key",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="Calculator",
        window_handle=555,
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Sent key.",
    )
    eng_off._record_step("key", "5", res_off, 0.0)
    assert len(rep_off.record.steps) == 1
    assert rep_off.record.steps[0].screenshot_references == []
    assert rep_off.record.screenshots == []


def test_desktop_click_detects_new_window_and_async_disappearance(tmp_path) -> None:
    """click() verifies state change when a new window opens or clicked control disappears asynchronously."""
    from types import SimpleNamespace
    from qa_bot.desktop.engine import WindowsDesktopEngine

    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = WindowsDesktopEngine(paths=paths, auto_screenshots=False)

    fake_ctrl = SimpleNamespace(click_input=MagicMock())
    ctrl_model = DesktopControl(control_type="ListItem", name="Blank workbook", visible=True, enabled=True)
    win_info = WindowInfo(handle=100, title="App Home", visible=True, enabled=True)

    eng._resolve_single_control = lambda **_kw: (fake_ctrl, ctrl_model, win_info)  # type: ignore[method-assign]

    # Case 1: New top-level window opens after click -> VERIFIED and active window updated
    win_calls = {"n": 0}

    def fake_list_windows(visible_only=True):
        win_calls["n"] += 1
        if win_calls["n"] == 1:
            return [win_info]
        return [win_info, WindowInfo(handle=200, title="Book1 - App", visible=True, enabled=True)]

    eng.list_windows = fake_list_windows  # type: ignore[method-assign]
    eng.inspect_window = lambda **_kw: DesktopSnapshot(window=win_info, controls=[ctrl_model])  # type: ignore[method-assign]

    res = eng.click(DesktopTargetSpec(name="Blank workbook", control_type="ListItem", window_title="App Home"))
    assert res.verification_status == VerificationStatus.VERIFIED
    assert res.window_handle == 200
    assert res.window_title == "Book1 - App"
    assert eng._active_window_handle == 200

    # Case 2: Target disappears after a brief async delay (settle poll) -> VERIFIED
    snap_calls = {"n": 0}

    def fake_inspect(**_kw):
        snap_calls["n"] += 1
        if snap_calls["n"] <= 2:
            return DesktopSnapshot(window=win_info, controls=[ctrl_model])
        return DesktopSnapshot(
            window=WindowInfo(handle=100, title="App Home", visible=True, enabled=True),
            controls=[DesktopControl(control_type="Document", name="Sheet1", visible=True, enabled=True)],
        )

    eng.list_windows = lambda visible_only=True: [win_info]  # type: ignore[method-assign]
    eng.inspect_window = fake_inspect  # type: ignore[method-assign]
    res2 = eng.click(DesktopTargetSpec(name="Blank workbook", control_type="ListItem", window_handle=100))
    assert res2.verification_status == VerificationStatus.VERIFIED


def test_resolve_single_control_relaxes_control_type_after_ui_refresh(tmp_path) -> None:
    """If a control's control_type changes after a UI transition, _resolve_single_control locates it by name."""
    from types import SimpleNamespace
    from qa_bot.desktop.engine import WindowsDesktopEngine

    class _Ctrl:
        def __init__(self, name: str, ctrl_type: str, handle: int):
            self._name = name
            self.handle = handle
            self.element_info = SimpleNamespace(
                control_type=ctrl_type, name=name, automation_id=None, class_name="C",
                framework_id="UIA", process_id=1, is_keyboard_focusable=True, handle=handle,
            )

        def children(self):
            return []

        def window_text(self):
            return self._name

        def friendly_class_name(self):
            return self.element_info.control_type

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def has_keyboard_focus(self):
            return False

        def rectangle(self):
            return SimpleNamespace(left=0, top=0, right=50, bottom=20)

    root = _Ctrl("Win", "Window", 1)
    updated_btn = _Ctrl("Blank workbook", "Button", 2)
    root.children = lambda: [updated_btn]  # type: ignore[method-assign]

    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = WindowsDesktopEngine(paths=paths, auto_screenshots=False)
    eng._resolve_window_wrapper = lambda **_kw: (  # type: ignore[method-assign]
        root,
        WindowInfo(handle=1, title="Win", visible=True, enabled=True),
    )

    _, found, _ = eng._resolve_single_control(name="Blank workbook", control_type="ListItem", window_title="Win")
    assert found.name == "Blank workbook"
    assert found.control_type == "Button"


def test_agent_confirms_uncertain_click_prevents_duplicate_click_and_reports_stale_failure(tmp_path) -> None:
    """Agent confirms async state change after UNCERTAIN click, skips duplicate click, and fails cleanly if unrecoverable."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    blank_item = DesktopControl(control_type="ListItem", name="Blank workbook", visible=True, enabled=True)
    sheet_edit = DesktopControl(control_type="Edit", name="Formula Bar", automation_id="FormulaBar", value="", visible=True, enabled=True)

    fake_desktop = MagicMock(spec=DesktopEngineInterface)
    fake_desktop.select_window.return_value = WindowInfo(handle=100, title="App")
    # Step 1: Backstage shows Blank workbook; Step 2: Workbook opened (Blank workbook gone, Formula Bar visible)
    fake_desktop.inspect_window.side_effect = [
        DesktopSnapshot(window=WindowInfo(handle=100, title="App"), controls=[blank_item]),
        DesktopSnapshot(window=WindowInfo(handle=200, title="Book1 - App"), controls=[sheet_edit]),
        DesktopSnapshot(window=WindowInfo(handle=200, title="Book1 - App"), controls=[sheet_edit.model_copy(update={"value": "hi"})]),
    ]
    fake_desktop.click.return_value = DesktopActionResult(
        action="click",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="App",
        window_handle=100,
        control=blank_item,
        verification_status=VerificationStatus.UNCERTAIN,
        verification_notes="click dispatched, no immediate change.",
    )
    fake_desktop.type_text.return_value = DesktopActionResult(
        action="type",
        engine=EngineType.WINDOWS_DESKTOP,
        target_method="semantic_uia",
        dispatched=True,
        executed=True,
        window_title="Book1 - App",
        window_handle=200,
        control=sheet_edit.model_copy(update={"value": "hi"}),
        verification_status=VerificationStatus.VERIFIED,
        verification_notes="Typed 'hi'.",
    )

    approvals = []
    provider = MagicMock(spec=OpenRouterProvider)
    # LLM proposes Blank workbook on step 1 (UNCERTAIN), then tries Blank workbook AGAIN on step 2 (must be skipped without approval/click!),
    # then types 'hi' into Formula Bar on step 3.
    provider.complete_json.side_effect = [
        json.dumps({"action": "click", "reasoning": "Select Blank workbook", "is_consequential": True, "target": {"name": "Blank workbook", "control_type": "ListItem"}}),
        json.dumps({"action": "click", "reasoning": "Retry Blank workbook", "is_consequential": True, "target": {"name": "Blank workbook", "control_type": "ListItem"}}),
        json.dumps({"action": "type", "reasoning": "Type hi", "target": {"name": "Formula Bar", "automation_id": "FormulaBar", "control_type": "Edit"}, "input_text": "hi"}),
    ]

    agent = DesktopTaskAgent(
        desktop_engine=fake_desktop,
        router=HybridEngineRouter(desktop_engine=fake_desktop, reporter=rep),
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=6, require_approval=True),
        reporter=rep,
        approval_callback=lambda act, tgt: approvals.append((act.action.value, tgt)) or True,
    )
    res = agent.run(goal="Type 'hi' into Formula Bar", window_title="App")
    assert res.status == RunStatus.COMPLETED
    assert res.goal_achieved is True
    # Blank workbook was clicked ONLY ONCE and approval was NEVER requested a second time
    assert fake_desktop.click.call_count == 1
    assert len(approvals) == 1

    # Unrecoverable missing target in refreshed UIA tree fails cleanly with clear recovery error
    rep_fail = RunReporter(paths=paths, emit_terminal=False)
    fake_fail = MagicMock(spec=DesktopEngineInterface)
    fake_fail.select_window.return_value = WindowInfo(handle=100, title="App")
    fake_fail.inspect_window.return_value = DesktopSnapshot(
        window=WindowInfo(handle=100, title="App"),
        controls=[sheet_edit],
    )
    provider_fail = MagicMock(spec=OpenRouterProvider)
    provider_fail.complete_json.return_value = json.dumps(
        {"action": "click", "reasoning": "Click missing item", "target": {"name": "NonExistent", "control_type": "ListItem"}}
    )
    agent_fail = DesktopTaskAgent(
        desktop_engine=fake_fail,
        router=HybridEngineRouter(desktop_engine=fake_fail, reporter=rep_fail),
        provider=provider_fail,
        safety=SafetyConfig(max_steps_per_run=5, require_approval=False),
        reporter=rep_fail,
    )
    res_fail = agent_fail.run(goal="Click NonExistent", window_title="App")
    assert res_fail.status == RunStatus.FAILED
    assert "could not be located after refreshing uia tree" in res_fail.summary.lower()
    assert fake_fail.click.call_count == 0

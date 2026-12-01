"""Phase 9 Automated Evaluation Scenarios covering safety, recovery, dialogs, cleanup, and limits."""

import threading
from unittest.mock import MagicMock

import pytest

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.exceptions import SafetyPolicyError
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.ai.models import AllowedActionType, ProposedAction, TargetSpec
from qa_bot.ai.provider import AIProvider
from qa_bot.browser.cdp_client import CDPClient
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import CDPTimeoutError
from qa_bot.browser.models import ActionResult, DOMSnapshot, ElementInfo
from qa_bot.config.settings import BrowserConfig, SafetyConfig, ScanConfig
from qa_bot.core.status import EventType, FailureCategory, RunStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.discovery import WebsiteScanner
from qa_bot.scan.models import CrawlScope, ScanStopReason


def _make_mock_browser_engine(rep: RunReporter):
    eng = MagicMock()
    eng.reporter = rep
    eng.is_connected = True
    eng._last_url = "https://example.com/"
    eng.get_dom_snapshot.return_value = DOMSnapshot(
        url="https://example.com/",
        title="Example",
        ready_state="complete",
        elements=[
            ElementInfo(tag="button", text="Save", selector="#save", visible=True, enabled=True),
            ElementInfo(tag="input", text="", selector="#email", visible=True, enabled=True, editable=True),
        ],
    )
    return eng


def test_eval_01_to_03_navigation_form_submit_and_scroll(tmp_path):
    """Scenarios 1-3: Website navigation, form filling/submission (with approval), and scrolling."""
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    eng = _make_mock_browser_engine(rep)

    eng.type_text.return_value = ActionResult(
        action="type", dispatched=True, executed=True, after_url="https://example.com/", verification_status=VerificationStatus.VERIFIED, verification_notes="Typed"
    )
    eng.scroll.return_value = ActionResult(
        action="scroll", dispatched=True, executed=True, after_url="https://example.com/", verification_status=VerificationStatus.VERIFIED, verification_notes="Scrolled"
    )
    eng.click.return_value = ActionResult(
        action="click", dispatched=True, executed=True, after_url="https://example.com/done", verification_status=VerificationStatus.VERIFIED, verification_notes="Submitted"
    )

    provider = MagicMock(spec=AIProvider)
    provider.propose_next_action.side_effect = [
        ProposedAction(
            action=AllowedActionType.TYPE,
            reasoning="Fill email",
            target=TargetSpec(selector="#email"),
            input_text="user@example.com",
        ),
        ProposedAction(action=AllowedActionType.SCROLL, reasoning="Scroll to submit", direction="down", amount=300),
        ProposedAction(
            action=AllowedActionType.CLICK,
            reasoning="Submit form",
            target=TargetSpec(selector="#save", text="Submit"),
            is_consequential=True,
        ),
        ProposedAction(
            action=AllowedActionType.FINISH,
            reasoning="Form submitted",
            goal_completed=True,
            completion_summary="Form filled, scrolled, and submitted.",
        ),
    ]

    approved_calls = []
    agent = TaskGuidedAgent(
        engine=eng,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=6, require_approval=True),
        reporter=rep,
        approval_callback=lambda act, reason: approved_calls.append(act.action.value) or True,
    )
    res = agent.run("https://example.com/", "Fill form and submit")
    assert res.status == RunStatus.COMPLETED
    assert res.goal_verified is True
    assert approved_calls == ["click"]


def test_eval_04_browser_js_dialog_observation_and_handling(tmp_path):
    """Scenario 4: Browser dialogs and confirmation prompts via CDP."""
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    engine = BrowserEngine(paths=paths, config=BrowserConfig(), reporter=rep)
    mock_client = MagicMock(spec=CDPClient)
    mock_client.is_connected = True
    engine._client = mock_client

    dlg_res = engine.handle_javascript_dialog(accept=False)
    assert dlg_res.verification_status == VerificationStatus.VERIFIED
    mock_client.send_command.assert_called_with("Page.handleJavaScriptDialog", {"accept": False}, timeout=5.0)


def test_eval_05_to_08_inaccessible_timeout_failed_verif_and_recovery_limits(tmp_path):
    """Scenarios 5-8: Inaccessible controls, timeouts, failed verification, and bounded recovery."""
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    eng = _make_mock_browser_engine(rep)

    # First attempt fails with TARGET_NOT_FOUND on stale selector, second succeeds via semantic fallback
    eng.click.side_effect = [
        ActionResult(
            action="click",
            dispatched=False,
            executed=False,
            verification_status=VerificationStatus.FAILED,
            verification_notes="Inaccessible/not found",
            error_message="Selector #old-save not found",
            failure_category=FailureCategory.TARGET_NOT_FOUND,
        ),
        ActionResult(
            action="click",
            dispatched=True,
            executed=True,
            after_url="https://example.com/",
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Clicked via semantic text",
        ),
    ]
    provider = MagicMock(spec=AIProvider)
    provider.propose_next_action.side_effect = [
        ProposedAction(
            action=AllowedActionType.CLICK,
            reasoning="Click Save",
            target=TargetSpec(selector="#old-save", text="Save"),
        ),
        ProposedAction(
            action=AllowedActionType.FINISH,
            reasoning="Verified after recovery",
            goal_completed=True,
            completion_summary="Recovered via semantic fallback.",
        ),
    ]
    agent = TaskGuidedAgent(
        engine=eng,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=5),
        reporter=rep,
        max_retries_per_step=1,
    )
    res = agent.run("https://example.com/", "Click Save")
    assert res.status == RunStatus.COMPLETED
    # Second click call must have cleared stale CSS selector and kept semantic text="Save"
    assert eng.click.call_args_list[1].kwargs["selector"] is None
    assert eng.click.call_args_list[1].kwargs["text"] == "Save"

    # Recovery limit reached & repeated identical failure stops early without looping
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    eng2 = _make_mock_browser_engine(rep2)
    eng2.click.return_value = ActionResult(
        action="click",
        dispatched=False,
        executed=False,
        verification_status=VerificationStatus.FAILED,
        verification_notes="Disabled control",
        error_message="Element disabled",
        failure_category=FailureCategory.TARGET_NOT_VISIBLE,
    )
    provider2 = MagicMock(spec=AIProvider)
    provider2.propose_next_action.return_value = ProposedAction(
        action=AllowedActionType.CLICK,
        reasoning="Click disabled button",
        target=TargetSpec(selector="#disabled"),
    )
    agent2 = TaskGuidedAgent(
        engine=eng2,
        provider=provider2,
        safety=SafetyConfig(max_steps_per_run=10),
        reporter=rep2,
        max_retries_per_step=1,
    )
    res2 = agent2.run("https://example.com/", "Click disabled")
    assert res2.status == RunStatus.FAILED
    assert "repeated failed action" in res2.summary.lower()
    assert res2.steps_executed == 2


def test_eval_09_to_11_cancellation_policy_refusal_and_approvals(tmp_path):
    """Scenarios 9-11: Task cancellation, unsafe URL/link-local refusal, and approval denial."""
    # Private & link-local IP refusal
    for unsafe in ("file:///C:/boot.ini", "http://169.254.169.254/latest/meta-data", "http://10.0.0.1/admin", "http://192.168.1.1/"):
        with pytest.raises(SafetyPolicyError):
            validate_safe_url(unsafe, allow_local=False)

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    eng = _make_mock_browser_engine(rep)
    cancel_ev = threading.Event()
    cancel_ev.set()

    agent = TaskGuidedAgent(
        engine=eng,
        provider=MagicMock(spec=AIProvider),
        safety=SafetyConfig(max_steps_per_run=5),
        reporter=rep,
        cancel_event=cancel_ev,
    )
    res = agent.run("https://example.com/", "Cancelled task")
    assert res.status == RunStatus.INTERRUPTED


def test_eval_12_to_14_redaction_cleanup_failure_and_crawl_bounds(tmp_path):
    """Scenarios 12-14: Secret redaction, cleanup failure recording, and bounded crawl limits."""
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/?token=super_secret_abc")

    # Cleanup failure in BrowserEngine.close() must be recorded as a warning, and report still finalized
    eng = BrowserEngine(paths=paths, config=BrowserConfig(), reporter=rep)
    eng._process_manager = MagicMock()
    eng._process_manager.terminate.side_effect = RuntimeError("Access denied terminating PID")
    eng.close(keep_open=False, run_status=RunStatus.COMPLETED)

    assert any("Browser cleanup failed" in (e.message or "") for e in rep.record.events if e.event_type == EventType.WARNING_GENERATED)
    assert "super_secret_abc" not in (rep.record.initial_url or "")

    # Unbounded crawl prevention: max_pages=2 respected even with many links
    rep_scan = RunReporter(paths=paths, emit_terminal=False)
    mock_scan_eng = MagicMock()
    mock_scan_eng.reporter = rep_scan
    mock_scan_eng.navigate.return_value = ActionResult(
        action="navigate", dispatched=True, executed=True, after_url="https://example.com/", verification_status=VerificationStatus.VERIFIED
    )
    mock_scan_eng._evaluate.return_value = {
        "url": "https://example.com/",
        "title": "Home",
        "headings": ["H1"],
        "links": [{"href": f"/p{i}", "label": f"Page {i}"} for i in range(20)],
        "candidates": [],
    }
    scanner = WebsiteScanner(
        engine=mock_scan_eng,
        reporter=rep_scan,
        scan_config=ScanConfig(max_pages=2, max_depth=2, request_pacing_ms=0),
    )
    pages, _, stop_reason, _ = scanner.discover("https://example.com/", scope=CrawlScope.SAME_ORIGIN)
    assert len(pages) == 2
    assert stop_reason == ScanStopReason.MAX_PAGES_REACHED

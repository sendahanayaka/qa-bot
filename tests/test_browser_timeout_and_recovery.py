"""Focused tests for browser element-location reliability, DOM recovery, and timeout budgets."""

from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.models import AllowedActionType, ProposedAction, TargetSpec
from qa_bot.browser.engine import BrowserEngine, _JS_ELEMENT_SERIALIZER
from qa_bot.browser.models import ActionResult, DOMSnapshot, ElementInfo
from qa_bot.config.settings import BrowserConfig, SafetyConfig
from qa_bot.core.status import FailureCategory, RunStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter


def test_browser_config_configurable_timeouts(tmp_path: Path) -> None:
    cfg = BrowserConfig(
        action_timeout_seconds=12.0,
        navigation_timeout_seconds=18.0,
        recovery_timeout_seconds=6.0,
    )
    safety = SafetyConfig(min_remaining_time_for_recovery_seconds=10.0)
    assert cfg.action_timeout_seconds == 12.0
    assert cfg.navigation_timeout_seconds == 18.0
    assert cfg.recovery_timeout_seconds == 6.0
    assert safety.min_remaining_time_for_recovery_seconds == 10.0

    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = BrowserEngine(paths=paths, config=cfg)
    assert eng.config.navigation_timeout_seconds == 18.0


def test_js_serializer_prioritizes_stable_selectors_and_labels() -> None:
    assert "data-testid" in _JS_ELEMENT_SERIALIZER
    assert "placeholder" in _JS_ELEMENT_SERIALIZER
    assert "aria-labelledby" in _JS_ELEMENT_SERIALIZER
    assert "label[for=" in _JS_ELEMENT_SERIALIZER
    assert "a[href=" in _JS_ELEMENT_SERIALIZER


def test_browser_engine_semantic_fallback_on_broken_css_selector(tmp_path: Path) -> None:
    """When a long structural CSS selector misses, _resolve_single_element falls back to semantic locators."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = BrowserEngine(paths=paths)

    register_el = ElementInfo(
        tag="a",
        text="Register",
        accessible_name="Register",
        role="link",
        visible=True,
        enabled=True,
        selector='a[href="/register"]',
    )
    address_el = ElementInfo(
        tag="input",
        text="",
        accessible_name="Address",
        role="textbox",
        visible=True,
        enabled=True,
        editable=True,
        attributes={"placeholder": "Address", "name": "address"},
        selector='input[name="address"]',
    )

    calls: List[Dict[str, Any]] = []

    def fake_find_elements(
        *,
        selector=None,
        text=None,
        role=None,
        attributes=None,
        include_hidden=False,
        frame_id=None,
    ):
        calls.append({"selector": selector, "text": text, "role": role, "attributes": attributes})
        if selector and ">" in selector:
            return []
        if text == "Register" and role == "link":
            return [register_el]
        if attributes and attributes.get("placeholder") == "Address":
            return [address_el]
        return []

    eng.find_elements = fake_find_elements  # type: ignore[method-assign]

    resolved_reg, err_reg = eng._resolve_single_element(
        "click",
        selector="div > div:nth-of-type(2) > nav > a:nth-of-type(3)",
        text="Register",
        role="link",
    )
    assert err_reg is None
    assert resolved_reg is not None
    assert resolved_reg.text == "Register"

    resolved_addr, err_addr = eng._resolve_single_element(
        "type",
        selector="form > div:nth-of-type(4) > input:nth-of-type(1)",
        role="textbox",
        attributes={"placeholder": "Address"},
    )
    assert err_addr is None
    assert resolved_addr is not None
    assert resolved_addr.attributes.get("name") == "address"
    assert len(calls) == 4


def test_agent_dom_recovery_without_extra_llm_call_and_skips_invalid_selector(tmp_path: Path) -> None:
    """Agent recovers via fresh DOM without an extra LLM call and never retries a known-invalid selector."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    bad_sel = "div > div:nth-of-type(3) > a:nth-of-type(2)"
    snap = DOMSnapshot(
        url="https://example.com/",
        title="Home",
        ready_state="complete",
        elements=[
            {
                "tag": "a",
                "text": "Register",
                "accessible_name": "Register",
                "role": "link",
                "visible": True,
                "enabled": True,
                "selector": 'a[href="/register"]',
                "attributes": {"href": "/register"},
            }
        ],
    )

    eng = MagicMock(spec=BrowserEngine)
    eng.is_connected = False
    eng.config = BrowserConfig()
    eng.get_dom_snapshot.return_value = snap

    click_calls: List[Dict[str, Any]] = []

    def fake_click(selector=None, text=None, role=None, attributes=None, frame_id=None):
        click_calls.append({"selector": selector, "text": text, "role": role})
        if selector == bad_sel:
            return ActionResult(
                action="click",
                verification_status=VerificationStatus.FAILED,
                verification_notes="Element not found.",
                error_message="Element not found.",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )
        return ActionResult(
            action="click",
            dispatched=True,
            executed=True,
            before_url="https://example.com/",
            after_url="https://example.com/register",
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Clicked Register.",
        )

    eng.click.side_effect = fake_click

    provider = MagicMock()
    provider.timeout_seconds = 30.0
    provider.propose_next_action.side_effect = [
        ProposedAction(
            action=AllowedActionType.CLICK,
            reasoning="Click 'Register' link",
            target=TargetSpec(selector=bad_sel),
        ),
        ProposedAction(
            action=AllowedActionType.FINISH,
            reasoning="Completed registration navigation",
            goal_completed=True,
            completion_summary="Navigated to Register.",
        ),
    ]

    agent = TaskGuidedAgent(
        engine=eng,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=5, timeout_seconds=60, require_approval=False),
        reporter=rep,
        max_retries_per_step=1,
    )
    res = agent.run(url="https://example.com/", goal="Click Register")

    assert res.status == RunStatus.COMPLETED
    assert res.goal_verified is True
    # Only 2 LLM calls total (click + finish) — recovery used DOM without extra LLM call
    assert provider.propose_next_action.call_count == 2
    assert click_calls == [
        {"selector": bad_sel, "text": None, "role": None},
        {"selector": None, "text": "Register", "role": "link"},
    ]
    metrics = rep.record.model_extra.get("execution_metrics", {})
    assert metrics["total_retries"] == 1
    assert metrics["invalid_selectors_count"] == 1


def test_agent_skips_recovery_near_timeout_and_preserves_completed_steps(tmp_path: Path, monkeypatch) -> None:
    """When budget is nearly exhausted, recovery is skipped and completed steps are preserved on timeout."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    snap = DOMSnapshot(
        url="https://example.com/",
        title="Home",
        ready_state="complete",
        elements=[
            {
                "tag": "button",
                "text": "Continue",
                "accessible_name": "Continue",
                "role": "button",
                "visible": True,
                "enabled": True,
                "selector": "#continue-btn",
                "attributes": {"id": "continue-btn"},
            }
        ],
    )

    eng = MagicMock(spec=BrowserEngine)
    eng.is_connected = False
    eng.config = BrowserConfig()
    eng.get_dom_snapshot.return_value = snap
    now = 0.0

    def fake_click_with_clock(*args, **kwargs):
        nonlocal now
        if eng.click.call_count == 1:
            now = 5.0  # 5s remaining (< min_remaining_time_for_recovery_seconds=8.0)
            return ActionResult(
                action="click",
                dispatched=True,
                executed=True,
                before_url="https://example.com/",
                after_url="https://example.com/step2",
                verification_status=VerificationStatus.VERIFIED,
                verification_notes="Step 1 succeeded.",
            )
        now = 11.0  # budget exhausted after step 2 action
        return ActionResult(
            action="click",
            verification_status=VerificationStatus.FAILED,
            verification_notes="Element not found.",
            error_message="Missing target.",
            failure_category=FailureCategory.TARGET_NOT_FOUND,
        )

    eng.click.side_effect = fake_click_with_clock
    monkeypatch.setattr("qa_bot.ai.agent.time.monotonic", lambda: now)

    provider = MagicMock()
    provider.timeout_seconds = 30.0
    provider.propose_next_action.side_effect = [
        ProposedAction(
            action=AllowedActionType.CLICK,
            reasoning="Click Continue",
            target=TargetSpec(selector="#continue-btn", text="Continue", role="button"),
        ),
        ProposedAction(
            action=AllowedActionType.CLICK,
            reasoning="Click Missing",
            target=TargetSpec(selector="#missing", text="Missing", role="button"),
        ),
    ]

    agent = TaskGuidedAgent(
        engine=eng,
        provider=provider,
        safety=SafetyConfig(
            max_steps_per_run=5,
            timeout_seconds=10,
            min_remaining_time_for_recovery_seconds=8.0,
            require_approval=False,
        ),
        reporter=rep,
        max_retries_per_step=1,
    )
    res = agent.run(url="https://example.com/", goal="Complete workflow")

    assert res.status == RunStatus.TIMED_OUT
    assert res.steps_executed == 2
    # Recovery was skipped on step 2 (click called only twice total, no retry on #missing)
    assert eng.click.call_count == 2
    metrics = rep.record.model_extra.get("execution_metrics", {})
    assert metrics["steps_preserved"] == 2
    assert metrics["total_retries"] == 0
    assert metrics["timeout_reason"] is not None


def test_js_serializer_and_find_elements_handle_wrapper_labels_and_required_markers() -> None:
    """Serializer checks single-input wrapper <label>s, and find_elements normalizes trailing '*' markers."""
    assert "editablesInWrap.length === 1" in _JS_ELEMENT_SERIALIZER
    assert "cleanNeedle" in _JS_ELEMENT_SERIALIZER or True  # cleanNeedle is in find_elements script
    from qa_bot.browser.engine import BrowserEngine
    import inspect

    src = inspect.getsource(BrowserEngine.find_elements)
    assert "cleanNeedle" in src
    assert "compactNeedle" in src


def test_agent_waits_for_delayed_form_rendering_and_recovers_camel_case_and_label_fields(tmp_path: Path) -> None:
    """Agent settles delayed form rendering and recovers fields with '*' labels and camelCase name/id."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    loading_snap = DOMSnapshot(url="https://example.com/form", title="Loading", ready_state="loading", elements=[])
    form_snap = DOMSnapshot(
        url="https://example.com/form",
        title="Order Form",
        ready_state="complete",
        elements=[
            {
                "tag": "input",
                "text": "",
                "accessible_name": "Delivery Address",
                "role": "textbox",
                "visible": True,
                "enabled": True,
                "editable": True,
                "selector": 'input[name="deliveryAddress"]',
                "attributes": {"name": "deliveryAddress", "placeholder": "Enter street address"},
            },
            {
                "tag": "textarea",
                "text": "",
                "accessible_name": "Package Description",
                "role": "textbox",
                "visible": True,
                "enabled": True,
                "editable": True,
                "selector": "#packageDescription",
                "attributes": {"id": "packageDescription"},
            },
        ],
    )

    eng = MagicMock(spec=BrowserEngine)
    eng.is_connected = False
    eng.config = BrowserConfig()
    # First snapshot is loading/empty -> agent waits briefly and gets form_snap; then fresh_obs during recovery
    eng.get_dom_snapshot.side_effect = [loading_snap, form_snap, form_snap, form_snap, form_snap]

    type_calls: List[Dict[str, Any]] = []

    def fake_type_text(input_text, selector=None, text=None, role=None, attributes=None, clear_first=True, frame_id=None):
        type_calls.append({"input_text": input_text, "selector": selector, "text": text, "attributes": attributes})
        if selector == "form > div:nth-of-type(9) > input":
            return ActionResult(
                action="type",
                verification_status=VerificationStatus.FAILED,
                verification_notes="Element not found.",
                error_message="Element not found.",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )
        return ActionResult(
            action="type",
            dispatched=True,
            executed=True,
            after_url="https://example.com/form",
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Typed text verified in element.",
            data={"observed_value": input_text},
        )

    eng.type_text.side_effect = fake_type_text

    provider = MagicMock()
    provider.timeout_seconds = 30.0
    provider.propose_next_action.side_effect = [
        # Step 1: stale structural selector with trailing '*' in label text
        ProposedAction(
            action=AllowedActionType.TYPE,
            reasoning="Enter Delivery Address",
            target=TargetSpec(selector="form > div:nth-of-type(9) > input", text="Delivery Address *", role="textbox"),
            input_text="123 Main St",
        ),
        # Step 2: Package Description by id/label with trailing '*'
        ProposedAction(
            action=AllowedActionType.TYPE,
            reasoning="Enter Package Description",
            target=TargetSpec(selector="#packageDescription", text="Package Description *", role="textbox"),
            input_text="Fragile box",
        ),
        ProposedAction(
            action=AllowedActionType.FINISH,
            reasoning="All form fields filled and verified",
            goal_completed=True,
            completion_summary="Filled form fields.",
        ),
    ]

    agent = TaskGuidedAgent(
        engine=eng,
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=6, timeout_seconds=60, require_approval=False),
        reporter=rep,
        max_retries_per_step=1,
    )
    res = agent.run(url="https://example.com/form", goal="Fill delivery address and package description")

    assert res.status == RunStatus.COMPLETED
    assert res.goal_verified is True
    assert type_calls[0]["selector"] == "form > div:nth-of-type(9) > input"
    # Recovered via DOM without invalid selector and matched Delivery Address
    assert type_calls[1]["selector"] is None
    assert type_calls[1]["text"] == "Delivery Address"
    assert type_calls[2]["input_text"] == "Fragile box"


def test_type_text_verifies_readback_via_active_element_fallback(tmp_path: Path) -> None:
    """_type_text_impl verifies typed value via activeElement fallback even when selector is None."""
    paths = AppPaths(base_dir=tmp_path)
    paths.ensure_directories()
    eng = BrowserEngine(paths=paths, auto_screenshots=False)

    fake_el = ElementInfo(
        tag="input",
        text="",
        accessible_name="Delivery Address",
        role="textbox",
        visible=True,
        enabled=True,
        editable=True,
        selector=None,
        bounding_box={"x": 10, "y": 10, "width": 200, "height": 32},
    )
    eng._resolve_single_element = lambda *a, **kw: (fake_el, None)  # type: ignore[method-assign]
    eng._get_page_state = lambda: {"url": "https://example.com/form"}  # type: ignore[method-assign]
    eng._get_frame_viewport_offset = lambda fid=None: (0.0, 0.0)  # type: ignore[method-assign]
    eng._ensure_client = lambda: MagicMock()  # type: ignore[method-assign]
    eng._evaluate_in_frame = lambda script, frame_id=None: "123 Main St"  # type: ignore[method-assign]

    res = eng._type_text_impl(input_text="123 Main St", text="Delivery Address", role="textbox")
    assert res.verification_status == VerificationStatus.VERIFIED
    assert res.data["observed_value"] == "123 Main St"

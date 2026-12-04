"""Tests for dynamic navigation discovery, JS/SPA navigation, stale elements, and loop/safety guards."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.models import AllowedActionType, PageObservation, ProposedAction, TargetSpec
from qa_bot.ai.provider import AIProvider
from qa_bot.browser.models import ActionResult, DOMSnapshot, ElementInfo
from qa_bot.config.settings import SafetyConfig
from qa_bot.core.models import StepRecord
from qa_bot.core.status import FailureCategory, RunStatus, StepStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter


class _ScriptedNavProvider(AIProvider):
    def __init__(self, actions: List[ProposedAction]) -> None:
        self._actions = list(actions)
        self.observations: List[PageObservation] = []

    def complete_json(self, system_prompt: str, user_prompt: str, cancel_event=None) -> str:
        return "{}"

    def propose_next_action(self, observation: PageObservation, goal: str, history: List[Dict[str, Any]], cancel_event=None) -> ProposedAction:
        self.observations.append(observation)
        if self._actions:
            return self._actions.pop(0)
        return ProposedAction(
            action=AllowedActionType.FINISH,
            reasoning="Done",
            goal_completed=True,
            completion_summary="Visited navigation items.",
        )


class _FakeNavEngine:
    def __init__(self, snapshots: List[DOMSnapshot], click_handler: Any, reporter: RunReporter) -> None:
        self._snapshots = list(snapshots)
        self._click_handler = click_handler
        self.reporter = reporter
        self.closed = False

    def start(self, initial_url: str) -> None:
        self.reporter.record_step(
            StepRecord(
                run_id=self.reporter.run_id,
                step_id="step_001",
                action="navigate",
                target=initial_url,
                page_url=initial_url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
                screenshot_references=["screenshots/step_001_nav.png"],
            )
        )

    def get_dom_snapshot(self, max_elements: int = 80) -> DOMSnapshot:
        if len(self._snapshots) > 1:
            return self._snapshots.pop(0)
        return self._snapshots[0]

    def click(self, selector=None, text=None, role=None, attributes=None) -> ActionResult:
        res = self._click_handler(selector=selector, text=text, role=role, attributes=attributes)
        step_id = self.reporter.next_step_id()
        self.reporter.record_step(
            StepRecord(
                run_id=self.reporter.run_id,
                step_id=step_id,
                action="click",
                target=text or selector or role or "element",
                page_url=res.after_url,
                status=StepStatus.COMPLETED if res.verification_status == VerificationStatus.VERIFIED else StepStatus.FAILED,
                verification_status=res.verification_status,
                error_message=res.error_message,
                screenshot_references=[f"screenshots/{step_id}.png"],
            )
        )
        return res

    def close(self, keep_open: bool = False, run_status: RunStatus = RunStatus.COMPLETED, error_summary=None) -> None:
        self.closed = True
        self.reporter.record.status = run_status


def _nav_el(text: str, selector: str, dest: str | None, *, is_nav: bool = True, role: str = "link", tag: str = "a") -> ElementInfo:
    return ElementInfo(
        tag=tag,
        text=text,
        accessible_name=text,
        is_navigation=is_nav,
        nav_destination=dest,
        role=role,
        visible=True,
        enabled=True,
        selector=selector,
    )


def test_static_and_js_rendered_spa_navigation_tracks_visited_and_distinguishes_buttons(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    reporter = RunReporter(paths=paths, emit_terminal=False)

    # First snapshot empty (simulating JS hydration delay), second snapshot has nav + unrelated button
    empty_snap = DOMSnapshot(url="https://app.example.com/", title="Loading...", ready_state="complete", elements=[])
    home_snap = DOMSnapshot(
        url="https://app.example.com/",
        title="Home",
        ready_state="complete",
        elements=[
            _nav_el("About", "#nav-about", "https://app.example.com/#/about"),
            _nav_el("Pricing", "#nav-pricing", "https://app.example.com/#/pricing"),
            _nav_el("Delete Account", "#btn-delete", None, is_nav=False, role="button", tag="button"),
        ],
    )
    about_snap = DOMSnapshot(
        url="https://app.example.com/#/about",
        title="About",
        ready_state="complete",
        elements=[
            _nav_el("About", "#nav-about", "https://app.example.com/#/about"),
            _nav_el("Pricing", "#nav-pricing", "https://app.example.com/#/pricing"),
        ],
    )
    pricing_snap = DOMSnapshot(
        url="https://app.example.com/#/pricing",
        title="Pricing",
        ready_state="complete",
        elements=[
            _nav_el("About", "#nav-about", "https://app.example.com/#/about"),
            _nav_el("Pricing", "#nav-pricing", "https://app.example.com/#/pricing"),
        ],
    )

    def _on_click(selector=None, text=None, role=None, attributes=None) -> ActionResult:
        if selector == "#nav-about" or text == "About":
            return ActionResult(
                action="click",
                dispatched=True,
                executed=True,
                before_url="https://app.example.com/",
                after_url="https://app.example.com/#/about",
                verification_status=VerificationStatus.VERIFIED,
                verification_notes="SPA route updated to #/about",
            )
        return ActionResult(
            action="click",
            dispatched=True,
            executed=True,
            before_url="https://app.example.com/#/about",
            after_url="https://app.example.com/#/pricing",
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="SPA route updated to #/pricing",
        )

    engine = _FakeNavEngine([empty_snap, home_snap, about_snap, pricing_snap], _on_click, reporter)
    provider = _ScriptedNavProvider(
        [
            ProposedAction(action=AllowedActionType.CLICK, reasoning="Click About", target=TargetSpec(selector="#nav-about", text="About")),
            ProposedAction(action=AllowedActionType.CLICK, reasoning="Click Pricing", target=TargetSpec(selector="#nav-pricing", text="Pricing")),
            ProposedAction(action=AllowedActionType.FINISH, reasoning="All nav items visited", goal_completed=True, completion_summary="Done"),
        ]
    )

    agent = TaskGuidedAgent(
        engine=engine,  # type: ignore[arg-type]
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=10, require_approval=False),
        reporter=reporter,
    )
    res = agent.run(url="https://app.example.com/", goal="Open this website and click every navigation item.")

    assert res.status == RunStatus.COMPLETED
    assert res.goal_verified is True

    # Observation 1 saw nav items (About, Pricing) and excluded non-nav button (Delete Account) from navigation_summary
    obs1 = provider.observations[0]
    nav_labels = [n["label"] for n in obs1.navigation_summary]
    assert nav_labels == ["About", "Pricing"]
    assert obs1.navigation_summary[0]["visited"] is False

    # Observation 2 marked About as visited
    obs2 = provider.observations[1]
    about_entry = next(n for n in obs2.navigation_summary if n["label"] == "About")
    assert about_entry["visited"] is True
    assert "https://app.example.com/#/about" in obs2.visited_urls

    attempts = reporter.record.model_extra.get("navigation_attempts", [])
    assert len(attempts) == 2
    assert all(a["verification_status"] == "verified" for a in attempts)
    assert all(len(a["screenshot_references"]) == 1 for a in attempts)


def test_stale_selector_retries_with_semantic_locator_and_blocks_duplicates_and_cross_domain(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    reporter = RunReporter(paths=paths, emit_terminal=False)

    snap = DOMSnapshot(
        url="https://app.example.com/",
        title="Home",
        ready_state="complete",
        elements=[
            _nav_el("Docs", "#new-docs-id", "https://app.example.com/docs"),
            _nav_el("External Partner", "#ext-link", "https://evil-external.org/out"),
        ],
    )

    click_calls: List[Dict[str, Any]] = []

    def _on_click(selector=None, text=None, role=None, attributes=None) -> ActionResult:
        click_calls.append({"selector": selector, "text": text})
        # Stale selector fails first; semantic retry (selector=None, text="Docs") succeeds
        if selector == "#stale-docs-id":
            return ActionResult(
                action="click",
                verification_status=VerificationStatus.FAILED,
                verification_notes="Element not found",
                error_message="Stale selector",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )
        return ActionResult(
            action="click",
            dispatched=True,
            executed=True,
            before_url="https://app.example.com/",
            after_url="https://app.example.com/docs",
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Navigated to /docs",
        )

    engine = _FakeNavEngine([snap, snap, snap, snap], _on_click, reporter)
    provider = _ScriptedNavProvider(
        [
            # 1. Stale selector -> triggers refresh + semantic retry
            ProposedAction(
                action=AllowedActionType.CLICK,
                reasoning="Click Docs",
                target=TargetSpec(selector="#stale-docs-id", text="Docs", role="link"),
            ),
            # 2. Cross-domain link -> blocked gracefully without crashing
            ProposedAction(
                action=AllowedActionType.CLICK,
                reasoning="Click External Partner",
                target=TargetSpec(selector="#ext-link", text="External Partner"),
            ),
            # 3. Duplicate already-visited Docs -> skipped cleanly
            ProposedAction(
                action=AllowedActionType.CLICK,
                reasoning="Click Docs again",
                target=TargetSpec(selector="#new-docs-id", text="Docs"),
            ),
            ProposedAction(
                action=AllowedActionType.FINISH,
                reasoning="Completed same-origin navigation",
                goal_completed=True,
                completion_summary="Visited Docs; skipped duplicate and external link.",
            ),
        ]
    )

    agent = TaskGuidedAgent(
        engine=engine,  # type: ignore[arg-type]
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=10, require_approval=False),
        reporter=reporter,
    )
    res = agent.run(url="https://app.example.com/", goal="Click every navigation item.")

    assert res.status == RunStatus.COMPLETED
    # Stale selector failed once, then semantic retry (selector=None, text='Docs') succeeded
    assert click_calls == [
        {"selector": "#stale-docs-id", "text": "Docs"},
        {"selector": None, "text": "Docs"},
    ]
    attempts = reporter.record.model_extra.get("navigation_attempts", [])
    statuses = [a["verification_status"] for a in attempts]
    assert "verified" in statuses
    assert "blocked_cross_domain" in statuses
    assert "skipped_duplicate" in statuses


def test_failed_navigation_recorded_gracefully(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    reporter = RunReporter(paths=paths, emit_terminal=False)
    snap = DOMSnapshot(
        url="https://app.example.com/",
        title="Home",
        ready_state="complete",
        elements=[_nav_el("Broken Link", "#broken", "https://app.example.com/404")],
    )

    def _on_click(selector=None, text=None, role=None, attributes=None) -> ActionResult:
        return ActionResult(
            action="click",
            dispatched=True,
            executed=False,
            verification_status=VerificationStatus.FAILED,
            verification_notes="Navigation timed out",
            error_message="Timeout waiting for page",
            failure_category=FailureCategory.NAVIGATION_ERROR,
        )

    engine = _FakeNavEngine([snap], _on_click, reporter)
    provider = _ScriptedNavProvider(
        [
            ProposedAction(
                action=AllowedActionType.CLICK,
                reasoning="Click Broken Link",
                target=TargetSpec(selector="#broken", text="Broken Link"),
            ),
            ProposedAction(
                action=AllowedActionType.FINISH,
                reasoning="Broken Link failed to navigate",
                goal_completed=False,
                completion_summary="Navigation failed.",
            ),
        ]
    )

    agent = TaskGuidedAgent(
        engine=engine,  # type: ignore[arg-type]
        provider=provider,
        safety=SafetyConfig(max_steps_per_run=6, require_approval=False),
        reporter=reporter,
    )
    res = agent.run(url="https://app.example.com/", goal="Click every navigation item.")
    assert res.status == RunStatus.FAILED
    attempts = reporter.record.model_extra.get("navigation_attempts", [])
    assert len(attempts) == 1
    assert attempts[0]["verification_status"] == "failed"

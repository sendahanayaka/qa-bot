"""Bounded Observe -> Plan -> Act -> Verify agent orchestrator for Task-Guided Testing."""

from datetime import datetime, timezone
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse, urlunparse

from qa_bot.ai.exceptions import (
    AICancelledError,
    AIError,
    AIResponseError,
    AITimeoutError,
    SafetyPolicyError,
)
from qa_bot.ai.guardrails import (
    detect_prompt_injection,
    is_consequential_action,
    sanitize_observation,
    validate_safe_url,
)
from qa_bot.ai.models import AllowedActionType, GuidedTestResult, ProposedAction
from qa_bot.ai.provider import AIProvider
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.models import ActionResult
from qa_bot.config.settings import SafetyConfig
from qa_bot.core.models import StepRecord
from qa_bot.core.status import EventType, FailureCategory, RunStatus, StepStatus, VerificationStatus
from qa_bot.reporting.sanitizer import redact_typed_input, sanitize_text
from qa_bot.reporting.service import RunReporter

ApprovalCallback = Callable[[ProposedAction, str], bool]


def _normalize_nav_url(raw_url: str) -> str:
    """Normalize a URL for duplicate-destination tracking while preserving SPA hash routes."""
    try:
        parsed = urlparse(raw_url.strip())
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        path = parsed.path.rstrip("/") or "/"
        frag = parsed.fragment if parsed.fragment.startswith("/") or parsed.fragment.startswith("!") else ""
        return urlunparse((scheme, netloc, path, "", parsed.query, frag))
    except Exception:
        return raw_url.strip()


def _match_nav_element(proposed: ProposedAction, elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Find the matching element metadata from the current observation."""
    tgt = proposed.target
    if not tgt:
        return None
    for el in elements:
        if tgt.selector and el.get("selector") == tgt.selector:
            return el
    if tgt.text:
        needle = tgt.text.strip().lower()
        for el in elements:
            txt = str(el.get("text") or "").strip().lower()
            acc = str(el.get("accessible_name") or "").strip().lower()
            if needle == txt or needle == acc or (needle and (needle in txt or needle in acc)):
                if not tgt.role or str(el.get("role") or "").lower() == tgt.role.lower():
                    return el
    return None


def _authenticated(observation: Any) -> bool:
    """Use visible sign-out controls as evidence of an authenticated session."""
    return any(
        element.get("visible") and re.search(r"\b(log\s*out|sign\s*out)\b", " ".join(
            str(element.get(key) or "") for key in ("text", "accessible_name")
        ), re.IGNORECASE)
        for element in observation.elements
    )


def _remaining_budget_seconds(started_monotonic: float, effective_timeout: float) -> float:
    return max(0.0, float(effective_timeout) - (time.monotonic() - started_monotonic))


def _recover_target_from_observation(
    proposed: ProposedAction,
    fresh_obs: Any,
    invalid_selectors: set[str],
) -> Optional[ProposedAction]:
    """Lightweight DOM-based target recovery without an extra LLM planning call."""
    tgt = proposed.target
    if not tgt or not getattr(fresh_obs, "elements", None):
        return None

    needles: List[str] = []
    if tgt.text:
        needles.append(tgt.text.strip().lower())
    for attr_key in ("placeholder", "aria-label", "name", "title", "data-testid", "id"):
        val = (tgt.attributes or {}).get(attr_key)
        if val:
            needles.append(str(val).strip().lower())
    if not needles and proposed.reasoning:
        for m in re.findall(r"['\"]([^'\"]{2,60})['\"]", proposed.reasoning):
            needles.append(m.strip().lower())

    want_role = (tgt.role or "").strip().lower()
    want_editable = proposed.action == AllowedActionType.TYPE
    best_el: Optional[Dict[str, Any]] = None
    best_score = 0

    for el in fresh_obs.elements:
        if not el.get("visible"):
            continue
        if want_editable and not el.get("editable"):
            continue
        el_role = str(el.get("role") or "").strip().lower()
        if want_role and el_role and el_role != want_role:
            continue

        attrs = el.get("attributes") or {}
        candidates = [
            str(el.get("accessible_name") or "").strip().lower(),
            str(el.get("text") or "").strip().lower(),
            str(attrs.get("placeholder") or "").strip().lower(),
            str(attrs.get("aria-label") or "").strip().lower(),
            str(attrs.get("name") or "").strip().lower(),
            str(attrs.get("id") or "").strip().lower(),
            str(attrs.get("title") or "").strip().lower(),
        ]
        score = 0
        for raw_needle in needles:
            if not raw_needle:
                continue
            clean_needle = re.sub(r"[\s*:]+$", "", raw_needle).strip()
            compact_needle = re.sub(r"[\s_-]+", "", clean_needle)
            if any(c == raw_needle or (clean_needle and re.sub(r"[\s*:]+$", "", c).strip() == clean_needle) for c in candidates if c):
                score = max(score, 10)
            elif any(
                raw_needle in c
                or c in raw_needle
                or (clean_needle and (clean_needle in c or c in clean_needle))
                or (compact_needle and len(compact_needle) >= 3 and compact_needle in re.sub(r"[\s_-]+", "", c))
                for c in candidates
                if c
            ):
                score = max(score, 5)
        if score == 0 and want_role and el_role == want_role and not needles:
            score = 3
        if score > best_score:
            best_score = score
            best_el = el

    if not best_el:
        return None

    el_attrs = best_el.get("attributes") or {}
    new_text = (
        best_el.get("accessible_name")
        or best_el.get("text")
        or el_attrs.get("placeholder")
        or el_attrs.get("aria-label")
        or tgt.text
    )
    new_attrs: Dict[str, str] = {}
    for k in ("data-testid", "name", "placeholder", "aria-label"):
        if el_attrs.get(k):
            new_attrs[k] = str(el_attrs[k])
    has_semantic = bool(new_text or best_el.get("role") or tgt.role or new_attrs)
    new_sel = None if has_semantic else best_el.get("selector")
    if new_sel in invalid_selectors:
        new_sel = None

    updated_target = tgt.model_copy(
        update={
            "selector": new_sel,
            "text": str(new_text)[:200] if new_text else tgt.text,
            "role": best_el.get("role") or tgt.role,
            "attributes": new_attrs or tgt.attributes,
        }
    )
    return proposed.model_copy(update={"target": updated_target})


def _target_in_observation(action: ProposedAction, observation: Any) -> bool:
    target = action.target
    if not target:
        return True
    clean_text = re.sub(r"[\s*:]+$", "", (target.text or "").strip().lower()).strip()
    compact_text = re.sub(r"[\s_-]+", "", clean_text)
    for element in observation.elements:
        if not element.get("visible"):
            continue
        if target.selector and element.get("selector") == target.selector:
            return True
        if clean_text:
            attrs = element.get("attributes") or {}
            fields = [
                str(element.get("text") or "").lower(),
                str(element.get("accessible_name") or "").lower(),
                str(attrs.get("placeholder") or "").lower(),
                str(attrs.get("aria-label") or "").lower(),
                str(attrs.get("name") or "").lower(),
                str(attrs.get("id") or "").lower(),
            ]
            if any(
                clean_text in f or (compact_text and len(compact_text) >= 3 and compact_text in re.sub(r"[\s_-]+", "", f))
                for f in fields
                if f
            ):
                return True
        if target.role and element.get("role") == target.role and not target.selector and not target.text:
            return True
    return False


class TaskGuidedAgent:
    """Executes natural-language testing goals using an Observe -> Plan -> Act -> Verify loop."""

    def __init__(
        self,
        engine: BrowserEngine,
        provider: AIProvider,
        safety: SafetyConfig,
        reporter: RunReporter,
        approval_callback: Optional[ApprovalCallback] = None,
        allow_local: bool = False,
        max_retries_per_step: int = 1,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.engine = engine
        self.provider = provider
        self.safety = safety
        self.reporter = reporter
        self.approval_callback = approval_callback
        self.allow_local = allow_local
        self.max_retries_per_step = max(0, max_retries_per_step)
        self.cancel_event = cancel_event or threading.Event()

    def _execute_browser_action(self, proposed: ProposedAction) -> ActionResult:
        """Dispatch strictly allowlisted BrowserEngine methods."""
        act = proposed.action
        tgt = proposed.target

        if act == AllowedActionType.CLICK and tgt:
            return self.engine.click(
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.TYPE and tgt:
            return self.engine.type_text(
                input_text=proposed.input_text or "",
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.KEY:
            return self.engine.press_key(proposed.key or "")
        if act == AllowedActionType.HOVER and tgt:
            return self.engine.hover(
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.SCROLL:
            return self.engine.scroll(
                direction=proposed.direction or "down",
                amount=proposed.amount if proposed.amount is not None else 400,
                selector=tgt.selector if tgt else None,
            )
        if act == AllowedActionType.NAVIGATE:
            return self.engine.navigate(proposed.url or "")
        if act == AllowedActionType.SCREENSHOT:
            step_id = self.reporter.next_step_id()
            t0 = time.monotonic()
            shot_res = self.engine.capture_screenshot(label="agent_capture", full_page=False, step_id=step_id)
            self.engine._record_action_outcome(step_id, "screenshot", "page", shot_res, t0)
            return shot_res
        if act == AllowedActionType.WAIT:
            wait_sec = proposed.wait_seconds if proposed.wait_seconds is not None else 1.0
            if self.cancel_event.wait(wait_sec):
                raise AICancelledError("Run cancelled by user or caller.")
            return ActionResult(
                action="wait",
                dispatched=True,
                executed=True,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Waited {wait_sec:.1f}s.",
            )

        return ActionResult(
            action=act.value,
            dispatched=False,
            executed=False,
            verification_status=VerificationStatus.FAILED,
            verification_notes=f"Unsupported action '{act.value}'.",
            error_message=f"Action '{act.value}' is not permitted.",
            failure_category=FailureCategory.SAFETY_POLICY_REFUSAL,
        )

    def _record_policy_refusal(self, action_name: str, target: str, reason: str, page_url: Optional[str]) -> None:
        step_id = self.reporter.next_step_id()
        self.reporter.emit_event(
            EventType.ACTION_FAILED,
            f"Safety policy refusal ({action_name}): {reason}",
            step_id=step_id,
            payload={"action": action_name, "target": target},
            terminal_tag="SAFETY",
            is_error=True,
        )
        self.reporter.record_step(
            StepRecord(
                run_id=self.reporter.run_id,
                step_id=step_id,
                action=action_name,
                target=target,
                page_url=page_url,
                status=StepStatus.FAILED,
                verification_status=VerificationStatus.FAILED,
                verification_evidence=reason,
                error_type=FailureCategory.SAFETY_POLICY_REFUSAL.value,
                error_message=reason,
            )
        )

    def run(
        self,
        url: str,
        goal: str,
        max_steps: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
        keep_open: bool = False,
    ) -> GuidedTestResult:
        """Run the bounded Observe -> Plan -> Act -> Verify loop for the given URL and goal."""
        effective_max_steps = min(max_steps or self.safety.max_steps_per_run, self.safety.max_steps_per_run)
        effective_timeout = min(timeout_seconds or self.safety.timeout_seconds, self.safety.timeout_seconds)

        # Validate initial target URL before launching browser
        validate_safe_url(
            url,
            initial_url=url,
            allowed_domains=self.safety.allowed_domains,
            allow_local=self.allow_local,
        )

        final_status = RunStatus.FAILED
        error_summary: Optional[str] = None
        goal_verified = False
        completion_summary = ""
        steps_executed = 0
        verified_count = 0
        agent_verified_steps = 0
        last_step_failed = False
        repeated_failed_counts: Dict[tuple[str, str], int] = {}
        history: List[Dict[str, Any]] = []
        norm_init = _normalize_nav_url(url)
        visited_urls: List[str] = [norm_init] if norm_init else []
        visited_nav_keys: set[str] = set(visited_urls)
        navigation_attempts: List[Dict[str, Any]] = []
        approvals_log: List[Dict[str, Any]] = []
        duplicate_nav_skips = 0
        last_observed_url: Optional[str] = None
        started_monotonic = time.monotonic()
        browser_cfg = getattr(self.engine, "config", None)
        raw_nav_timeout = getattr(browser_cfg, "navigation_timeout_seconds", 20.0)
        nav_timeout = float(raw_nav_timeout) if isinstance(raw_nav_timeout, (int, float)) else 20.0
        raw_min_rec = getattr(self.safety, "min_remaining_time_for_recovery_seconds", 12.0)
        min_recovery_budget = float(raw_min_rec) if isinstance(raw_min_rec, (int, float)) else 12.0
        invalid_selectors: set[str] = set()
        total_retries = 0
        total_recovery_duration_ms = 0.0
        timeout_reason: Optional[str] = None

        try:
            if self.cancel_event.is_set():
                self.reporter.start_run(initial_url=url)
                raise AICancelledError("Run cancelled by user or caller.")
            if getattr(self.engine, "is_connected", False):
                if url and url != "about:blank":
                    try:
                        self.engine.navigate(url, timeout=min(nav_timeout, max(1.0, float(effective_timeout))))
                    except TypeError:
                        self.engine.navigate(url)
            else:
                self.engine.start(initial_url=url)
            # Initial navigation counts as verified if it succeeded
            if self.reporter.record.steps and self.reporter.record.steps[-1].verification_status == VerificationStatus.VERIFIED:
                verified_count += 1

            for step_idx in range(1, effective_max_steps + 1):
                if self.cancel_event.is_set():
                    raise AICancelledError("Run cancelled by user or caller.")

                remaining = _remaining_budget_seconds(started_monotonic, effective_timeout)
                if remaining <= 0:
                    timeout_reason = f"Execution budget of {effective_timeout}s exhausted before step {step_idx}."
                    error_summary = f"Run exceeded timeout limit of {effective_timeout}s."
                    self.reporter.record_warning(timeout_reason)
                    final_status = RunStatus.TIMED_OUT
                    break

                # 1. OBSERVE (always refresh DOM snapshot; allow brief SPA/form hydration if loading or empty)
                snapshot = self.engine.get_dom_snapshot(max_elements=100)
                settle_tries = 0
                while settle_tries < 4 and (
                    getattr(snapshot, "ready_state", "complete") == "loading"
                    or ((step_idx == 1 or last_observed_url is not None) and not snapshot.elements)
                ):
                    if _remaining_budget_seconds(started_monotonic, effective_timeout) <= 1.0:
                        break
                    if self.cancel_event.wait(0.25):
                        raise AICancelledError("Run cancelled by user or caller.")
                    snapshot = self.engine.get_dom_snapshot(max_elements=100)
                    settle_tries += 1
                obs = sanitize_observation(snapshot)
                page_changed = last_observed_url is not None and obs.url != last_observed_url
                last_observed_url = obs.url
                obs.visited_urls = list(visited_urls)
                nav_summary: List[Dict[str, Any]] = []
                for el in obs.elements:
                    if not el.get("is_navigation"):
                        continue
                    dest = el.get("nav_destination")
                    norm_dest = _normalize_nav_url(dest) if isinstance(dest, str) and dest else None
                    is_ext = False
                    if isinstance(dest, str) and dest.startswith(("http://", "https://")):
                        try:
                            validate_safe_url(
                                dest,
                                initial_url=url,
                                allowed_domains=self.safety.allowed_domains,
                                allow_local=self.allow_local,
                            )
                        except SafetyPolicyError:
                            is_ext = True
                    nav_summary.append(
                        {
                            "label": el.get("accessible_name") or el.get("text") or el.get("selector"),
                            "role": el.get("role"),
                            "selector": el.get("selector"),
                            "destination": dest,
                            "visited": bool(norm_dest and norm_dest in visited_nav_keys),
                            "external": is_ext,
                        }
                    )
                obs.navigation_summary = nav_summary
                if detect_prompt_injection(obs):
                    self.reporter.record_warning(
                        "Potential prompt-injection pattern detected in untrusted page content; safety policy enforced."
                    )

                # 2. PLAN (with bounded replanning on invalid/malformed model responses)
                proposed: Optional[ProposedAction] = None
                plan_attempts = 1 + self.max_retries_per_step
                for plan_try in range(1, plan_attempts + 1):
                    remaining_plan = _remaining_budget_seconds(started_monotonic, effective_timeout)
                    if remaining_plan <= 0:
                        timeout_reason = f"Execution budget of {effective_timeout}s exhausted during planning at step {step_idx}."
                        error_summary = timeout_reason
                        final_status = RunStatus.TIMED_OUT
                        break
                    if plan_try > 1 and remaining_plan < min_recovery_budget:
                        timeout_reason = (
                            f"Skipped replanning at step {step_idx}: remaining budget ({remaining_plan:.1f}s) "
                            f"below recovery threshold ({min_recovery_budget:.1f}s)."
                        )
                        self.reporter.record_warning(timeout_reason)
                        error_summary = timeout_reason
                        final_status = RunStatus.TIMED_OUT
                        break
                    orig_provider_timeout = getattr(self.provider, "timeout_seconds", None)
                    if isinstance(orig_provider_timeout, (int, float)) and orig_provider_timeout > 0:
                        self.provider.timeout_seconds = max(1.0, min(float(orig_provider_timeout), remaining_plan))
                    try:
                        proposed = self.provider.propose_next_action(
                            obs, goal, history, cancel_event=self.cancel_event
                        )
                        break
                    except AIResponseError as exc:
                        if plan_try >= plan_attempts:
                            raise
                        self.reporter.record_recovery(
                            f"Invalid AI action response (attempt {plan_try}/{plan_attempts}): {sanitize_text(str(exc))}. Replanning..."
                        )
                    finally:
                        if orig_provider_timeout is not None:
                            self.provider.timeout_seconds = orig_provider_timeout
                if final_status == RunStatus.TIMED_OUT:
                    break
                assert proposed is not None
                if proposed.action in (AllowedActionType.CLICK, AllowedActionType.TYPE) and proposed.target:
                    if _authenticated(obs) and re.search(r"\b(log\s*in|sign\s*in)\b", " ".join(
                        filter(None, (proposed.target.text, proposed.reasoning))
                    ), re.IGNORECASE):
                        history.append({"step": step_idx, "action": "skip_login", "verification": "authenticated",
                                        "notes": "Visible sign-out control confirms an active session."})
                        self.reporter.record_recovery("Skipped login because the current page shows an authenticated session.")
                        continue
                    if page_changed and obs.elements and not _target_in_observation(proposed, obs):
                        history.append({"step": step_idx, "action": proposed.action.value,
                                        "target": proposed.target.describe(), "verification": "target_not_found",
                                        "notes": "Target absent from current DOM observation; replan from current page."})
                        self.reporter.record_recovery("Target absent from current DOM; replanning from a fresh observation.")
                        fail_sig = (proposed.action.value, proposed.target.describe())
                        repeated_failed_counts[fail_sig] = repeated_failed_counts.get(fail_sig, 0) + 1
                        if repeated_failed_counts[fail_sig] >= 2:
                            error_summary = f"Stopped after repeated failed action '{proposed.action.value}' on '{proposed.target.describe()}'."
                            final_status = RunStatus.FAILED
                            break
                        continue
                target_desc = (
                    proposed.url
                    or (proposed.target.describe() if proposed.target else None)
                    or proposed.key
                    or proposed.direction
                    or ""
                )
                if proposed.action == AllowedActionType.TYPE:
                    target_desc = f"{target_desc} ({redact_typed_input(proposed.input_text or '', target_desc)})"

                self.reporter.emit_event(
                    EventType.LOG_EMITTED,
                    f"Plan step {step_idx}: {proposed.action.value} -> {sanitize_text(proposed.reasoning)}",
                    payload={"action": proposed.action.value, "target": sanitize_text(target_desc)},
                    terminal_tag="PLAN",
                )

                # 3. FINISH CHECK (must be backed by verified evidence, not immediately after unresolved failures)
                if proposed.action == AllowedActionType.FINISH:
                    completion_summary = sanitize_text(proposed.completion_summary or proposed.reasoning)
                    if proposed.goal_completed and agent_verified_steps > 0 and not last_step_failed:
                        if re.search(r"\b(order|purchase|booking)\b", goal, re.IGNORECASE) and not re.search(
                            r"\b(success|confirmed|created|placed|thank you)\b", obs.text_preview, re.IGNORECASE
                        ):
                            error_summary = "Completion could not be verified from the current page."
                            final_status = RunStatus.FAILED
                            break
                        goal_verified = True
                        final_status = RunStatus.COMPLETED
                    elif proposed.goal_completed and last_step_failed:
                        goal_verified = False
                        final_status = RunStatus.FAILED
                        error_summary = (
                            "Agent proposed completion after failed action(s) without verified recovery."
                        )
                        self.reporter.record_warning(error_summary)
                    elif proposed.goal_completed and agent_verified_steps == 0:
                        goal_verified = False
                        final_status = RunStatus.FAILED
                        error_summary = "Agent proposed completion without any verified browser action evidence."
                        self.reporter.record_warning(error_summary)
                    else:
                        goal_verified = False
                        final_status = RunStatus.FAILED
                        error_summary = completion_summary or "Testing goal was not satisfied."
                    break

                # 4. GUARDRAILS: URL validation for navigate
                if proposed.action == AllowedActionType.NAVIGATE and proposed.url:
                    try:
                        validate_safe_url(
                            proposed.url,
                            initial_url=url,
                            allowed_domains=self.safety.allowed_domains,
                            allow_local=self.allow_local,
                        )
                    except SafetyPolicyError as exc:
                        error_summary = str(exc)
                        self._record_policy_refusal("navigate", proposed.url, error_summary, obs.url)
                        final_status = RunStatus.FAILED
                        break

                # 5. GUARDRAILS: Consequential action approval gate
                consequential, cons_reason = is_consequential_action(proposed)
                current_approval_entry: Optional[Dict[str, Any]] = None
                if consequential and self.safety.require_approval:
                    req_ts = datetime.now(timezone.utc).isoformat()
                    self.reporter.emit_event(
                        EventType.APPROVAL_REQUESTED,
                        f"Approval requested for '{proposed.action.value}' on '{sanitize_text(target_desc)}': {sanitize_text(cons_reason)}",
                        payload={"action": proposed.action.value, "target": sanitize_text(target_desc), "reason": sanitize_text(cons_reason)},
                        terminal_tag="APPROVAL",
                    )
                    approved = False
                    decision_status = "denied"
                    if self.approval_callback is not None:
                        decision = self.approval_callback(proposed, cons_reason)
                        approved = bool(decision)
                        decision_status = getattr(decision, "status", "approved" if approved else "denied")
                    dec_ts = datetime.now(timezone.utc).isoformat()
                    self.reporter.emit_event(
                        EventType.APPROVAL_RESOLVED,
                        f"Approval {decision_status.replace('_', ' ')} for '{proposed.action.value}' on '{sanitize_text(target_desc)}'.",
                        payload={"action": proposed.action.value, "target": sanitize_text(target_desc), "approved": approved, "decision": decision_status},
                        terminal_tag="APPROVAL",
                    )
                    current_approval_entry = {
                        "step_index": step_idx,
                        "action": proposed.action.value,
                        "target": sanitize_text(target_desc),
                        "reason": sanitize_text(cons_reason),
                        "approved": approved,
                        "decision": decision_status,
                        "timed_out": decision_status == "timed_out",
                        "requested_at": req_ts,
                        "decided_at": dec_ts,
                        "executed": False,
                    }
                    approvals_log.append(current_approval_entry)
                    if not approved:
                        error_summary = f"Approval {decision_status.replace('_', ' ')} for '{proposed.action.value}' on '{sanitize_text(target_desc)}'."
                        final_status = RunStatus.TIMED_OUT if decision_status == "timed_out" else RunStatus.INTERRUPTED
                        break

                # 5b. GUARDRAILS: Prevent cross-domain or duplicate-destination navigation loops on CLICK
                if proposed.action == AllowedActionType.CLICK and proposed.target:
                    matched_el = _match_nav_element(proposed, obs.elements)
                    if matched_el and matched_el.get("nav_destination"):
                        dest_url = str(matched_el["nav_destination"])
                        if dest_url.startswith(("http://", "https://")):
                            try:
                                validate_safe_url(
                                    dest_url,
                                    initial_url=url,
                                    allowed_domains=self.safety.allowed_domains,
                                    allow_local=self.allow_local,
                                )
                            except SafetyPolicyError as exc:
                                warn_msg = f"Blocked cross-domain click destination '{dest_url}': {exc}"
                                self.reporter.record_warning(warn_msg)
                                navigation_attempts.append(
                                    {
                                        "step": step_idx,
                                        "action": "click",
                                        "target": sanitize_text(target_desc),
                                        "destination": sanitize_text(dest_url),
                                        "verification_status": "blocked_cross_domain",
                                        "notes": warn_msg,
                                    }
                                )
                                history.append(
                                    {
                                        "step": step_idx,
                                        "action": "click",
                                        "target": sanitize_text(target_desc),
                                        "verification": "blocked_cross_domain",
                                        "notes": warn_msg,
                                    }
                                )
                                duplicate_nav_skips += 1
                                if duplicate_nav_skips >= 3:
                                    error_summary = warn_msg
                                    final_status = RunStatus.FAILED
                                    break
                                continue

                        norm_dest = _normalize_nav_url(dest_url)
                        if matched_el.get("is_navigation") and norm_dest in visited_nav_keys:
                            skip_msg = f"Skipped duplicate navigation to already-visited destination '{dest_url}'."
                            self.reporter.record_warning(skip_msg)
                            navigation_attempts.append(
                                {
                                    "step": step_idx,
                                    "action": "click",
                                    "target": sanitize_text(target_desc),
                                    "destination": sanitize_text(dest_url),
                                    "verification_status": "skipped_duplicate",
                                    "notes": skip_msg,
                                }
                            )
                            history.append(
                                {
                                    "step": step_idx,
                                    "action": "click",
                                    "target": sanitize_text(target_desc),
                                    "verification": "skipped_duplicate",
                                    "notes": skip_msg,
                                }
                            )
                            duplicate_nav_skips += 1
                            if duplicate_nav_skips >= 3:
                                error_summary = "Stopped after repeated attempts to revisit already-visited navigation destinations."
                                final_status = RunStatus.FAILED
                                break
                            continue

                # 6. ACT & VERIFY (with bounded retry + fresh observation/semantic fallback ONLY for non-consequential actions)
                fail_sig = (proposed.action.value, target_desc)
                if repeated_failed_counts.get(fail_sig, 0) >= 2:
                    error_summary = (
                        f"Stopped after repeated failed action '{proposed.action.value}' "
                        f"on '{target_desc}' with no progress."
                    )
                    self.reporter.record_warning(error_summary)
                    final_status = RunStatus.FAILED
                    break

                attempts = 1 if consequential else (1 + self.max_retries_per_step)
                res: Optional[ActionResult] = None
                action_to_run = proposed
                if (
                    action_to_run.target
                    and action_to_run.target.selector
                    and action_to_run.target.selector in invalid_selectors
                ):
                    recovered = _recover_target_from_observation(action_to_run, obs, invalid_selectors)
                    if recovered is not None:
                        action_to_run = recovered
                    else:
                        action_to_run = action_to_run.model_copy(
                            update={"target": action_to_run.target.model_copy(update={"selector": None})}
                        )
                action_t0 = time.monotonic()
                step_retries = 0
                step_recovery_ms = 0.0
                for attempt in range(1, attempts + 1):
                    if self.cancel_event.is_set():
                        raise AICancelledError("Run cancelled by user or caller.")
                    if attempt > 1:
                        remaining_rec = _remaining_budget_seconds(started_monotonic, effective_timeout)
                        if remaining_rec <= 0 or remaining_rec < min_recovery_budget:
                            skip_rec_msg = (
                                f"Skipped recovery for '{target_desc}': remaining budget ({remaining_rec:.1f}s) "
                                f"below recovery threshold ({min_recovery_budget:.1f}s)."
                            )
                            self.reporter.record_warning(skip_rec_msg)
                            if remaining_rec <= 0:
                                timeout_reason = skip_rec_msg
                                error_summary = skip_rec_msg
                                final_status = RunStatus.TIMED_OUT
                            break
                        rec_t0 = time.monotonic()
                        step_retries += 1
                        total_retries += 1
                        self.reporter.record_recovery(
                            f"Refreshing observation and attempting DOM recovery for '{proposed.action.value}' (attempt {attempt}/{attempts})."
                        )
                        if res is not None and res.failure_category == FailureCategory.TARGET_NOT_FOUND:
                            if self.cancel_event.wait(0.25):
                                raise AICancelledError("Run cancelled by user or caller.")
                        try:
                            fresh_obs = sanitize_observation(self.engine.get_dom_snapshot(max_elements=100))
                        except Exception:
                            step_recovery_ms += round((time.monotonic() - rec_t0) * 1000.0, 2)
                            break
                        if fresh_obs.url != obs.url:
                            step_recovery_ms += round((time.monotonic() - rec_t0) * 1000.0, 2)
                            history.append({"step": step_idx, "action": proposed.action.value,
                                            "verification": "page_changed", "notes": "Replan on the new page."})
                            break
                        if res is not None and res.failure_category == FailureCategory.TARGET_NOT_FOUND:
                            if action_to_run.target and action_to_run.target.selector:
                                invalid_selectors.add(action_to_run.target.selector)
                            recovered_action = _recover_target_from_observation(
                                action_to_run, fresh_obs, invalid_selectors
                            )
                            if recovered_action is not None:
                                action_to_run = recovered_action
                            elif (
                                action_to_run.target
                                and action_to_run.target.selector
                                and (action_to_run.target.text or action_to_run.target.role or action_to_run.target.attributes)
                            ):
                                action_to_run = action_to_run.model_copy(
                                    update={"target": action_to_run.target.model_copy(update={"selector": None})}
                                )
                            else:
                                step_recovery_ms += round((time.monotonic() - rec_t0) * 1000.0, 2)
                                break
                        if fresh_obs.elements and action_to_run.target and not _target_in_observation(action_to_run, fresh_obs):
                            step_recovery_ms += round((time.monotonic() - rec_t0) * 1000.0, 2)
                            break
                        step_recovery_ms += round((time.monotonic() - rec_t0) * 1000.0, 2)
                    if self.cancel_event.is_set():
                        raise AICancelledError("Run cancelled by user or caller.")
                    res = self._execute_browser_action(action_to_run)
                    if (
                        res.verification_status == VerificationStatus.FAILED
                        and res.failure_category == FailureCategory.TARGET_NOT_FOUND
                        and action_to_run.target
                        and action_to_run.target.selector
                    ):
                        invalid_selectors.add(action_to_run.target.selector)
                    if res.verification_status != VerificationStatus.FAILED:
                        break
                total_recovery_duration_ms += step_recovery_ms
                action_duration_ms = round((time.monotonic() - action_t0) * 1000.0, 2)
                self.reporter.emit_event(
                    EventType.LOG_EMITTED,
                    f"Step {step_idx} completed in {action_duration_ms:.0f}ms (retries={step_retries}, recovery={step_recovery_ms:.0f}ms).",
                    payload={
                        "step_idx": step_idx,
                        "action_duration_ms": action_duration_ms,
                        "retry_count": step_retries,
                        "recovery_duration_ms": step_recovery_ms,
                        "remaining_budget_s": round(_remaining_budget_seconds(started_monotonic, effective_timeout), 2),
                    },
                    terminal_tag="TIMING",
                )
                steps_executed += 1
                if final_status == RunStatus.TIMED_OUT:
                    break
                if res is None:
                    continue
                if current_approval_entry is not None:
                    current_approval_entry["executed"] = bool(res.executed)
                if res.verification_status == VerificationStatus.VERIFIED:
                    verified_count += 1
                    agent_verified_steps += 1
                    last_step_failed = False
                    repeated_failed_counts.pop(fail_sig, None)
                elif res.verification_status == VerificationStatus.FAILED:
                    last_step_failed = True
                    repeated_failed_counts[fail_sig] = repeated_failed_counts.get(fail_sig, 0) + 1
                else:
                    last_step_failed = False

                # 7. POST-ACTION REDIRECT CHECK & VISITED DESTINATION TRACKING
                current_url = res.after_url or obs.url
                if current_url and current_url != "about:blank":
                    try:
                        validate_safe_url(
                            current_url,
                            initial_url=url,
                            allowed_domains=self.safety.allowed_domains,
                            allow_local=self.allow_local,
                        )
                    except SafetyPolicyError as exc:
                        error_summary = f"Unsafe redirect detected: {exc}"
                        self._record_policy_refusal("redirect_check", current_url, error_summary, current_url)
                        final_status = RunStatus.FAILED
                        break

                if res.after_url:
                    norm_after = _normalize_nav_url(res.after_url)
                    if norm_after and norm_after not in visited_nav_keys:
                        visited_nav_keys.add(norm_after)
                        visited_urls.append(norm_after)

                if proposed.action in (AllowedActionType.CLICK, AllowedActionType.NAVIGATE):
                    last_step = self.reporter.record.steps[-1] if self.reporter.record.steps else None
                    navigation_attempts.append(
                        {
                            "step": step_idx,
                            "action": proposed.action.value,
                            "target": sanitize_text(target_desc),
                            "after_url": sanitize_text(res.after_url) if res.after_url else None,
                            "verification_status": res.verification_status.value,
                            "notes": sanitize_text(res.verification_notes),
                            "screenshot_references": list(last_step.screenshot_references) if last_step else [],
                        }
                    )

                history.append(
                    {
                        "step": step_idx,
                        "action": proposed.action.value,
                        "target": sanitize_text(target_desc),
                        "verification": res.verification_status.value,
                        "notes": sanitize_text(res.verification_notes),
                    }
                )
            else:
                error_summary = f"Reached maximum step limit ({effective_max_steps}) without goal completion."
                self.reporter.record_warning(error_summary)
                final_status = RunStatus.FAILED

        except (KeyboardInterrupt, AICancelledError) as exc:
            final_status = RunStatus.INTERRUPTED
            error_summary = str(exc) or "Interrupted by user."
        except AITimeoutError as exc:
            remaining_on_err = _remaining_budget_seconds(started_monotonic, effective_timeout)
            if remaining_on_err <= 1.0:
                final_status = RunStatus.TIMED_OUT
                timeout_reason = timeout_reason or str(exc)
            else:
                final_status = RunStatus.FAILED
            error_summary = str(exc)
        except AIError as exc:
            final_status = RunStatus.FAILED
            error_summary = str(exc)
        except Exception as exc:
            final_status = RunStatus.FAILED
            error_summary = sanitize_text(str(exc))
        finally:
            final_status = self.reporter.resolve_final_status(final_status)
            if final_status == RunStatus.CANCELLED:
                goal_verified = False
                completion_summary = "Run cancelled by user or caller."
            if timeout_reason:
                self.reporter.emit_event(
                    EventType.LOG_EMITTED,
                    f"Timeout reason: {timeout_reason} (preserved {steps_executed} steps).",
                    payload={
                        "timeout_reason": timeout_reason,
                        "steps_preserved": steps_executed,
                        "total_retries": total_retries,
                        "recovery_duration_ms": round(total_recovery_duration_ms, 2),
                    },
                    terminal_tag="TIMEOUT",
                )
            if hasattr(self.reporter.record, "model_extra") and isinstance(self.reporter.record.model_extra, dict):
                self.reporter.record.model_extra["navigation_attempts"] = navigation_attempts
                self.reporter.record.model_extra["visited_urls"] = visited_urls
                self.reporter.record.model_extra["execution_metrics"] = {
                    "total_retries": total_retries,
                    "recovery_duration_ms": round(total_recovery_duration_ms, 2),
                    "timeout_reason": timeout_reason,
                    "invalid_selectors_count": len(invalid_selectors),
                    "steps_preserved": steps_executed,
                }
                if approvals_log:
                    self.reporter.record.model_extra["approvals"] = approvals_log
            self.engine.close(keep_open=keep_open, run_status=final_status, error_summary=error_summary)

        return GuidedTestResult(
            run_id=self.reporter.run_id,
            status=final_status,
            goal=goal,
            goal_verified=goal_verified,
            steps_executed=steps_executed,
            summary=completion_summary or error_summary or "",
            report_paths=dict(self.reporter.record.report_paths),
        )

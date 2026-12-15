"""Safe hybrid workflow replay using fresh semantic target discovery and verification."""

from datetime import datetime, timezone
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from qa_bot.ai.exceptions import SafetyPolicyError
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.models import ActionResult
from qa_bot.config.settings import SafetyConfig
from qa_bot.core.status import EngineType, EventType, RunStatus, VerificationStatus
from qa_bot.desktop.engine import DesktopEngineInterface
from qa_bot.desktop.models import DesktopActionResult, DesktopTargetSpec
from qa_bot.reporting.sanitizer import is_sensitive_key, sanitize_text
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter
from qa_bot.workflows.models import WorkflowDefinition, WorkflowReplayResult, WorkflowStep
from qa_bot.workflows.store import substitute_placeholders, validate_workflow_and_params

ReplayApprovalCallback = Callable[[WorkflowStep, str], bool]
ReplayInterventionCallback = Callable[[WorkflowStep, str], bool]


class WorkflowReplayer:
    """Replays validated browser/desktop workflows with fresh target discovery and verification."""

    def __init__(
        self,
        *,
        reporter: RunReporter,
        safety: SafetyConfig,
        browser_engine: Optional[BrowserEngine] = None,
        desktop_engine: Optional[DesktopEngineInterface] = None,
        router: Optional[HybridEngineRouter] = None,
        approval_callback: Optional[ReplayApprovalCallback] = None,
        intervention_callback: Optional[ReplayInterventionCallback] = None,
        allow_local: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.reporter = reporter
        self.safety = safety
        self.browser_engine = browser_engine
        self.desktop_engine = desktop_engine
        self.router = router or HybridEngineRouter(
            browser_engine=browser_engine,
            desktop_engine=desktop_engine,
            reporter=reporter,
        )
        self.approval_callback = approval_callback
        self.intervention_callback = intervention_callback
        self.allow_local = allow_local
        self.cancel_event = cancel_event or threading.Event()

    def _record_approval(self, step: WorkflowStep, target_desc: str, approved: bool, reason: str) -> None:
        approvals = self.reporter.record.__dict__.get("approvals")
        if approvals is None and self.reporter.record.model_extra is not None:
            approvals = self.reporter.record.model_extra.setdefault("approvals", [])
        if isinstance(approvals, list):
            approvals.append(
                {
                    "action": step.action,
                    "target": sanitize_text(target_desc),
                    "reason": sanitize_text(reason),
                    "approved": approved,
                    "decided_at": datetime.now(timezone.utc).isoformat(),
                }
            )

    def _discover_fresh_browser_target(self, step: WorkflowStep) -> tuple[bool, str]:
        assert self.browser_engine is not None
        tgt = step.browser_target
        if not tgt or not tgt.has_locator():
            return False, "Browser step lacks a semantic locator."
        try:
            matches = self.browser_engine.find_elements(
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        except Exception as exc:
            return False, f"Fresh DOM target discovery failed: {exc}"
        visible_matches = [m for m in matches if m.visible]
        if not visible_matches:
            return False, f"Target '{tgt.describe()}' not found or not visible in fresh DOM observation."
        if len(visible_matches) > 1 and not tgt.selector:
            return False, f"Target '{tgt.describe()}' is ambiguous ({len(visible_matches)} visible matches)."
        return True, "Fresh DOM target verified."

    def _discover_fresh_desktop_target(self, step: WorkflowStep) -> tuple[bool, str]:
        assert self.desktop_engine is not None
        tgt = step.desktop_target
        if not tgt or not tgt.has_semantic_locator():
            return False, "Desktop step lacks a semantic UIA locator (bare coordinates are disallowed)."
        try:
            matches = self.desktop_engine.find_controls(
                name=tgt.name,
                automation_id=tgt.automation_id,
                control_type=tgt.control_type,
                role=tgt.role,
                window_title=tgt.window_title,
                window_handle=tgt.window_handle,
            )
        except Exception as exc:
            return False, f"Fresh UIA control discovery failed: {exc}"
        visible_matches = [m for m in matches if m.visible]
        if not visible_matches:
            return False, f"Desktop target '{tgt.describe()}' not found in fresh UIA inspection."
        return True, "Fresh UIA target verified."

    def replay(
        self,
        workflow: WorkflowDefinition,
        params: Optional[Dict[str, Any]] = None,
    ) -> WorkflowReplayResult:
        resolved_params, _ = validate_workflow_and_params(
            workflow,
            params,
            allow_local=self.allow_local,
            allowed_domains=self.safety.allowed_domains,
        )

        # Tag RunRecord for SQLite analytics
        if self.reporter.record.model_extra is not None:
            self.reporter.record.model_extra["execution_mode"] = "workflow_replay"
            self.reporter.record.model_extra["workflow_id"] = workflow.workflow_id

        self.reporter.start_run(initial_url=f"workflow://{workflow.workflow_id}@v{workflow.version}")

        started = time.monotonic()
        final_status = RunStatus.COMPLETED
        summary_msg = f"Workflow '{workflow.workflow_id}' v{workflow.version} completed."
        steps_executed = 0
        steps_verified = 0

        try:
            for step in workflow.steps:
                if self.cancel_event.is_set():
                    final_status = RunStatus.INTERRUPTED
                    summary_msg = "Workflow replay interrupted by user."
                    break
                if (time.monotonic() - started) >= self.safety.timeout_seconds:
                    final_status = RunStatus.TIMED_OUT
                    summary_msg = f"Workflow replay timed out after {self.safety.timeout_seconds}s."
                    break

                eff_url = substitute_placeholders(step.url, resolved_params)
                eff_input = substitute_placeholders(step.input_text, resolved_params)
                eff_key = substitute_placeholders(step.key, resolved_params)

                # Safety URL check for navigate steps
                if step.action == "navigate" and eff_url:
                    try:
                        validate_safe_url(
                            eff_url,
                            allow_local=self.allow_local,
                            allowed_domains=self.safety.allowed_domains,
                        )
                    except SafetyPolicyError as exc:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} blocked by URL safety policy: {exc}"
                        self.reporter.record_warning(summary_msg)
                        break

                # Consequential approval gate
                tgt_desc = (
                    step.browser_target.describe()
                    if step.browser_target
                    else (step.desktop_target.describe() if step.desktop_target else (eff_url or step.action))
                )
                is_conseq = bool(step.is_consequential or (eff_input and is_sensitive_key(tgt_desc)))
                if is_conseq and self.safety.require_approval:
                    approved = bool(self.approval_callback(step, tgt_desc)) if self.approval_callback else False
                    self._record_approval(step, tgt_desc, approved, "Consequential workflow step")
                    if self.cancel_event.is_set():
                        break
                    if not approved:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} ({step.action}) denied by approval policy."
                        self.reporter.record_warning(summary_msg)
                        break

                self.reporter.emit_event(
                    EventType.LOG_EMITTED,
                    f"Replaying step {step.step_index}/{len(workflow.steps)}: {step.action} ({step.engine.value})",
                    terminal_tag="REPLAY",
                )

                # Execute by engine with fresh target discovery
                if step.engine == EngineType.CDP_BROWSER:
                    if not self.browser_engine:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} requires BrowserEngine, which is not initialized."
                        break

                    if step.action in ("click", "type", "hover"):
                        found, find_msg = self._discover_fresh_browser_target(step)
                        if not found:
                            proceed = bool(self.intervention_callback(step, find_msg)) if self.intervention_callback else False
                            if not proceed:
                                final_status = RunStatus.FAILED
                                summary_msg = f"Step {step.step_index} halted: {find_msg}"
                                self.reporter.record_warning(summary_msg)
                                break
                            # Re-discover after human intervention
                            found2, find_msg2 = self._discover_fresh_browser_target(step)
                            if not found2:
                                final_status = RunStatus.FAILED
                                summary_msg = f"Step {step.step_index} halted after intervention: {find_msg2}"
                                break

                    if self.cancel_event.is_set():
                        break
                    res_b = self._exec_browser_step(step, eff_url, eff_input, eff_key)
                    steps_executed += 1
                    if res_b.verification_status == VerificationStatus.VERIFIED:
                        steps_verified += 1
                    elif res_b.verification_status == VerificationStatus.FAILED:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} ({step.action}) failed: {res_b.error_message or res_b.verification_notes}"
                        break
                    elif res_b.verification_status == VerificationStatus.UNCERTAIN:
                        proceed = bool(
                            self.intervention_callback(step, f"Step {step.step_index} verification UNCERTAIN: {res_b.verification_notes}")
                        ) if self.intervention_callback else False
                        if not proceed:
                            final_status = RunStatus.FAILED
                            summary_msg = f"Step {step.step_index} ({step.action}) uncertain: {res_b.verification_notes}"
                            break

                elif step.engine == EngineType.WINDOWS_DESKTOP:
                    if not self.desktop_engine:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} requires WindowsDesktopEngine, which is not initialized."
                        break

                    if step.action in ("click", "double_click", "type"):
                        found, find_msg = self._discover_fresh_desktop_target(step)
                        if not found:
                            proceed = bool(self.intervention_callback(step, find_msg)) if self.intervention_callback else False
                            if not proceed:
                                final_status = RunStatus.FAILED
                                summary_msg = f"Step {step.step_index} halted: {find_msg}"
                                self.reporter.record_warning(summary_msg)
                                break
                            found2, find_msg2 = self._discover_fresh_desktop_target(step)
                            if not found2:
                                final_status = RunStatus.FAILED
                                summary_msg = f"Step {step.step_index} halted after intervention: {find_msg2}"
                                break

                    if self.cancel_event.is_set():
                        break
                    res_d: DesktopActionResult = self.router.execute_desktop_action(
                        action=step.action,
                        target=step.desktop_target,
                        input_text=eff_input,
                        key=eff_key,
                        direction=step.direction or "down",
                        amount=step.amount or 3,
                        double_click=(step.action == "double_click"),
                        is_consequential=is_conseq,
                    )
                    steps_executed += 1
                    if res_d.verification_status == VerificationStatus.VERIFIED:
                        steps_verified += 1
                    elif res_d.verification_status == VerificationStatus.FAILED:
                        final_status = RunStatus.FAILED
                        summary_msg = f"Step {step.step_index} ({step.action}) failed: {res_d.error_message or res_d.verification_notes}"
                        break
                    elif res_d.verification_status == VerificationStatus.UNCERTAIN:
                        proceed = bool(
                            self.intervention_callback(step, f"Step {step.step_index} verification UNCERTAIN: {res_d.verification_notes}")
                        ) if self.intervention_callback else False
                        if not proceed:
                            final_status = RunStatus.FAILED
                            summary_msg = f"Step {step.step_index} ({step.action}) uncertain: {res_d.verification_notes}"
                            break
                else:
                    final_status = RunStatus.FAILED
                    summary_msg = f"Step {step.step_index} uses unsupported replay engine '{step.engine.value}'."
                    break
        except Exception as exc:
            final_status = RunStatus.FAILED
            summary_msg = sanitize_text(str(exc))
        finally:
            if self.cancel_event.is_set():
                final_status = RunStatus.INTERRUPTED
                summary_msg = "Workflow replay interrupted by user."
            final_status = self.reporter.resolve_final_status(final_status)
            if final_status == RunStatus.CANCELLED:
                summary_msg = "Workflow replay cancelled by user or caller."
            report_paths = self.reporter.finalize(
                status=final_status,
                error_summary=summary_msg if final_status != RunStatus.COMPLETED else None,
            )

        return WorkflowReplayResult(
            run_id=self.reporter.run_id,
            workflow_id=workflow.workflow_id,
            workflow_version=workflow.version,
            status=final_status,
            steps_total=len(workflow.steps),
            steps_executed=steps_executed,
            steps_verified=steps_verified,
            summary=summary_msg,
            report_paths=report_paths,
        )

    def _exec_browser_step(
        self,
        step: WorkflowStep,
        eff_url: Optional[str],
        eff_input: Optional[str],
        eff_key: Optional[str],
    ) -> ActionResult:
        assert self.browser_engine is not None
        act = step.action
        tgt = step.browser_target
        if act == "navigate":
            return self.browser_engine.navigate(eff_url or "")
        if act == "click" and tgt:
            return self.browser_engine.click(selector=tgt.selector, text=tgt.text, role=tgt.role, attributes=tgt.attributes)
        if act == "type" and tgt:
            return self.browser_engine.type_text(
                input_text=eff_input or "",
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == "key":
            return self.browser_engine.press_key(eff_key or "")
        if act == "hover" and tgt:
            return self.browser_engine.hover(selector=tgt.selector, text=tgt.text, role=tgt.role, attributes=tgt.attributes)
        if act == "scroll":
            return self.browser_engine.scroll(
                direction=step.direction or "down",
                amount=step.amount if step.amount is not None else 400,
                selector=tgt.selector if tgt else None,
            )
        if act == "screenshot":
            return self.browser_engine.capture_screenshot(label="workflow_replay")
        if act == "wait":
            self.cancel_event.wait(min(step.wait_seconds or 1.0, 10.0))
            return ActionResult(
                action="wait",
                dispatched=True,
                executed=True,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes="Waited.",
            )
        return ActionResult(
            action=act,
            dispatched=False,
            executed=False,
            verification_status=VerificationStatus.FAILED,
            verification_notes=f"Unsupported browser workflow action '{act}'.",
            error_message=f"Unsupported browser workflow action '{act}'.",
        )

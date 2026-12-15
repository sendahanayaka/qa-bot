"""Safe scan test execution and AutonomousScanOrchestrator."""

import threading
import time
from typing import Callable, List, Optional

import httpx

from qa_bot.ai.guardrails import is_consequential_action
from qa_bot.ai.models import AllowedActionType, ProposedAction
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import BrowserError, CDPConnectionError, CDPTimeoutError
from qa_bot.browser.models import ActionResult
from qa_bot.config.settings import AIConfig, SafetyConfig, ScanConfig
from qa_bot.core.status import EventType, FailureCategory, RunStatus, VerificationStatus
from qa_bot.reporting.sanitizer import sanitize_text
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.discovery import WebsiteScanner
from qa_bot.scan.models import (
    CrawlScope,
    GeneratedTestCase,
    ScanStopReason,
    ScanSummary,
    ScanTestResult,
    ScanTestStatus,
)
from qa_bot.scan.test_generator import generate_scan_tests
from qa_bot.scan.url_utils import normalize_url, validate_crawl_target

ScanApprovalCallback = Callable[[GeneratedTestCase], bool]


class ScanTestExecutor:
    """Executes validated, low-risk scan tests using BrowserEngine and RunReporter."""

    def __init__(
        self,
        engine: BrowserEngine,
        reporter: RunReporter,
        start_url: str,
        scope: CrawlScope,
        safety: SafetyConfig,
        scan_config: ScanConfig,
        approval_callback: Optional[ScanApprovalCallback] = None,
        allow_local: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.engine = engine
        self.reporter = reporter
        self.start_url = start_url
        self.scope = scope
        self.safety = safety
        self.scan_config = scan_config
        self.approval_callback = approval_callback
        self.allow_local = allow_local
        self.cancel_event = cancel_event or threading.Event()
        self.fatal_error: Optional[str] = None

    def _run_step(self, step: ProposedAction) -> ActionResult:
        act = step.action
        tgt = step.target
        if act == AllowedActionType.NAVIGATE:
            return self.engine.navigate(
                step.url or "",
                timeout=float(self.scan_config.navigation_timeout_seconds),
            )
        if act == AllowedActionType.CLICK and tgt:
            return self.engine.click(
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.HOVER and tgt:
            return self.engine.hover(
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.SCROLL:
            return self.engine.scroll(
                direction=step.direction or "down",
                amount=step.amount if step.amount is not None else 400,
                selector=tgt.selector if tgt else None,
            )
        if act == AllowedActionType.KEY:
            return self.engine.press_key(step.key or "")
        if act == AllowedActionType.TYPE and tgt:
            return self.engine.type_text(
                input_text=step.input_text or "",
                selector=tgt.selector,
                text=tgt.text,
                role=tgt.role,
                attributes=tgt.attributes,
            )
        if act == AllowedActionType.SCREENSHOT:
            sid = self.reporter.next_step_id()
            t0 = time.monotonic()
            shot = self.engine.capture_screenshot(label="scan_test", full_page=False, step_id=sid)
            self.engine._record_action_outcome(sid, "screenshot", "page", shot, t0)
            return shot
        if act == AllowedActionType.WAIT:
            sec = step.wait_seconds if step.wait_seconds is not None else 0.5
            self.cancel_event.wait(min(sec, 5.0))
            return ActionResult(
                action="wait",
                dispatched=True,
                executed=True,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Waited {min(sec, 5.0):.1f}s.",
            )
        return ActionResult(
            action=act.value,
            dispatched=False,
            executed=False,
            verification_status=VerificationStatus.FAILED,
            verification_notes=f"Unsupported scan test action '{act.value}'.",
            error_message=f"Unsupported scan test action '{act.value}'.",
        )

    def execute_tests(
        self,
        tests: List[GeneratedTestCase],
        started_monotonic: float,
    ) -> List[ScanTestResult]:
        results: List[ScanTestResult] = []
        max_exec = self.scan_config.max_tests

        for idx, tc in enumerate(tests):
            if self.fatal_error:
                results.append(
                    ScanTestResult(
                        test_id=tc.test_id,
                        title=tc.title,
                        source_page_url=tc.source_page_url,
                        source=tc.source,
                        safety_classification=tc.safety_classification,
                        requires_approval=tc.requires_approval,
                        status=ScanTestStatus.NOT_EXECUTED,
                        verification_status=VerificationStatus.NOT_VERIFIED,
                        evidence="Skipped after unrecoverable browser/CDP failure.",
                    )
                )
                continue

            if self.cancel_event.is_set() or (
                (time.monotonic() - started_monotonic) >= self.scan_config.timeout_seconds
            ) or idx >= max_exec:
                results.append(
                    ScanTestResult(
                        test_id=tc.test_id,
                        title=tc.title,
                        source_page_url=tc.source_page_url,
                        source=tc.source,
                        safety_classification=tc.safety_classification,
                        requires_approval=tc.requires_approval,
                        status=ScanTestStatus.NOT_EXECUTED,
                        verification_status=VerificationStatus.NOT_VERIFIED,
                        evidence="Skipped due to scan time/test limit or cancellation.",
                    )
                )
                continue

            # Check if test requires approval
            step_consequential = any(is_consequential_action(s)[0] for s in tc.steps)
            needs_approval = tc.requires_approval or step_consequential
            if needs_approval and self.safety.require_approval:
                approved = bool(self.approval_callback(tc)) if self.approval_callback else False
                if not approved:
                    self.reporter.emit_event(
                        EventType.LOG_EMITTED,
                        f"Test '{tc.title}' requires approval and was not executed.",
                        terminal_tag="APPROVAL",
                    )
                    results.append(
                        ScanTestResult(
                            test_id=tc.test_id,
                            title=tc.title,
                            source_page_url=tc.source_page_url,
                            source=tc.source,
                            safety_classification="requires_approval",
                            requires_approval=True,
                            status=ScanTestStatus.REQUIRES_APPROVAL,
                            verification_status=VerificationStatus.NOT_VERIFIED,
                            evidence="Consequential test requires explicit user approval.",
                        )
                    )
                    continue

            # Validate source page URL and any navigate step URLs before executing
            if self.cancel_event.is_set():
                continue
            src_ok, src_reason = validate_crawl_target(
                tc.source_page_url,
                start_url=self.start_url,
                scope=self.scope,
                allowed_domains=self.safety.allowed_domains,
                allow_local=self.allow_local,
            )
            if not src_ok:
                results.append(
                    ScanTestResult(
                        test_id=tc.test_id,
                        title=tc.title,
                        source_page_url=tc.source_page_url,
                        source=tc.source,
                        safety_classification=tc.safety_classification,
                        requires_approval=tc.requires_approval,
                        status=ScanTestStatus.FAILED,
                        verification_status=VerificationStatus.FAILED,
                        error_message=src_reason,
                    )
                )
                continue

            self.reporter.emit_event(
                EventType.LOG_EMITTED,
                f"Executing test [{tc.test_id}]: {tc.title}",
                terminal_tag="TEST",
            )

            # Navigate to source page if not already there
            nav_ok = True
            current_norm = normalize_url(self.engine._last_url or "")
            if current_norm != normalize_url(tc.source_page_url):
                remaining_s = max(1.0, self.scan_config.timeout_seconds - (time.monotonic() - started_monotonic))
                nav_timeout = min(float(self.scan_config.navigation_timeout_seconds), remaining_s)
                try:
                    nav_res = self.engine.navigate(
                        tc.source_page_url,
                        timeout=nav_timeout,
                    )
                except (CDPTimeoutError, CDPConnectionError, BrowserError) as exc:
                    nav_res = ActionResult(
                        action="navigate",
                        dispatched=True,
                        executed=False,
                        verification_status=VerificationStatus.FAILED,
                        verification_notes="Navigation failed due to browser/CDP error.",
                        error_message=str(exc),
                        failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
                    )
                if nav_res.verification_status == VerificationStatus.FAILED:
                    nav_ok = False
                    err_txt = nav_res.error_message or nav_res.verification_notes
                    if not self.cancel_event.is_set() and (nav_res.failure_category == FailureCategory.BROWSER_ENGINE_FAILURE or not getattr(
                        self.engine, "is_connected", True
                    )):
                        if not self.engine.recover_session(timeout=min(5.0, remaining_s)):
                            self.fatal_error = err_txt
                    results.append(
                        ScanTestResult(
                            test_id=tc.test_id,
                            title=tc.title,
                            source_page_url=tc.source_page_url,
                            source=tc.source,
                            safety_classification=tc.safety_classification,
                            requires_approval=tc.requires_approval,
                            status=ScanTestStatus.FAILED,
                            verification_status=VerificationStatus.FAILED,
                            error_message=err_txt,
                        )
                    )
            if not nav_ok:
                continue

            # Execute steps (never retry consequential actions)
            final_ver = VerificationStatus.NOT_VERIFIED
            evidence_notes: List[str] = []
            shot_paths: List[str] = []
            err_msg: Optional[str] = None

            for step in tc.steps:
                if step.action == AllowedActionType.NAVIGATE and step.url:
                    url_ok, url_reason = validate_crawl_target(
                        step.url,
                        start_url=self.start_url,
                        scope=self.scope,
                        allowed_domains=self.safety.allowed_domains,
                        allow_local=self.allow_local,
                    )
                    if not url_ok:
                        final_ver = VerificationStatus.FAILED
                        err_msg = url_reason
                        break

                max_attempts = 1 if (needs_approval or is_consequential_action(step)[0]) else 2
                res: Optional[ActionResult] = None
                for attempt in range(1, max_attempts + 1):
                    if self.cancel_event.is_set():
                        break
                    if attempt > 1:
                        self.reporter.record_recovery(f"Retrying step '{step.action.value}' in test '{tc.test_id}'.")
                    try:
                        res = self._run_step(step)
                    except (CDPTimeoutError, CDPConnectionError, BrowserError) as exc:
                        res = ActionResult(
                            action=step.action.value,
                            dispatched=True,
                            executed=False,
                            verification_status=VerificationStatus.FAILED,
                            verification_notes="Browser/CDP error during test step.",
                            error_message=str(exc),
                            failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
                        )
                    if self.cancel_event.is_set():
                        break
                    if res.failure_category == FailureCategory.BROWSER_ENGINE_FAILURE or not getattr(
                        self.engine, "is_connected", True
                    ):
                        rem = max(1.0, self.scan_config.timeout_seconds - (time.monotonic() - started_monotonic))
                        if not self.engine.recover_session(timeout=min(5.0, rem)):
                            self.fatal_error = res.error_message or res.verification_notes
                            break
                    if res.verification_status != VerificationStatus.FAILED:
                        break

                if self.cancel_event.is_set():
                    final_ver = VerificationStatus.NOT_VERIFIED
                    evidence_notes.append("Test cancelled before all steps finished.")
                    break
                assert res is not None
                final_ver = res.verification_status
                evidence_notes.append(sanitize_text(res.verification_notes))
                for ev in res.evidence:
                    shot_paths.append(ev.file_path)

                if res.after_url:
                    post_ok, post_reason = validate_crawl_target(
                        res.after_url,
                        start_url=self.start_url,
                        scope=self.scope,
                        allowed_domains=self.safety.allowed_domains,
                        allow_local=self.allow_local,
                    )
                    if not post_ok:
                        final_ver = VerificationStatus.FAILED
                        err_msg = f"Unsafe redirect: {post_reason}"
                        break

                if final_ver == VerificationStatus.FAILED:
                    err_msg = res.error_message or res.verification_notes
                    break

            if final_ver == VerificationStatus.VERIFIED:
                test_status = ScanTestStatus.VERIFIED
            elif final_ver == VerificationStatus.UNCERTAIN:
                test_status = ScanTestStatus.UNCERTAIN
            elif final_ver == VerificationStatus.FAILED:
                test_status = ScanTestStatus.FAILED
            else:
                test_status = ScanTestStatus.EXECUTED

            results.append(
                ScanTestResult(
                    test_id=tc.test_id,
                    title=tc.title,
                    source_page_url=tc.source_page_url,
                    source=tc.source,
                    safety_classification=tc.safety_classification,
                    requires_approval=tc.requires_approval,
                    status=test_status,
                    verification_status=final_ver,
                    evidence=" | ".join(evidence_notes),
                    screenshot_paths=shot_paths,
                    error_message=err_msg,
                )
            )

        return results


class AutonomousScanOrchestrator:
    """Coordinates bounded discovery, test generation, safe execution, and reporting."""

    def __init__(
        self,
        engine: BrowserEngine,
        reporter: RunReporter,
        scan_config: ScanConfig,
        safety_config: SafetyConfig,
        ai_config: AIConfig,
        approval_callback: Optional[ScanApprovalCallback] = None,
        allow_local: bool = False,
        use_ai: bool = True,
        execute_tests: Optional[bool] = None,
        http_client: Optional[httpx.Client] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.engine = engine
        self.reporter = reporter
        self.scan_config = scan_config
        self.safety_config = safety_config
        self.ai_config = ai_config
        self.approval_callback = approval_callback
        self.allow_local = allow_local
        self.use_ai = use_ai
        self.execute_tests = scan_config.execute_safe_tests if execute_tests is None else execute_tests
        self.http_client = http_client
        self.cancel_event = cancel_event or threading.Event()

    def run(
        self,
        url: str,
        scope: Optional[CrawlScope] = None,
        keep_open: bool = False,
    ) -> ScanSummary:
        norm_start = normalize_url(url) or url
        effective_scope = scope or CrawlScope(self.scan_config.scope)
        started_monotonic = time.monotonic()

        final_status = RunStatus.FAILED
        stop_reason = ScanStopReason.FATAL_ERROR
        error_summary: Optional[str] = None
        discovered_pages = []
        out_of_scope_links = []
        generated_tests: List[GeneratedTestCase] = []
        test_results: List[ScanTestResult] = []
        max_depth_reached = 0
        ai_available = False
        ai_status_msg = "AI test generation not run."

        try:
            if self.cancel_event.is_set():
                self.reporter.start_run(initial_url=norm_start)
            else:
                self.engine.start(initial_url="about:blank")
            scanner = WebsiteScanner(
                engine=self.engine,
                reporter=self.reporter,
                scan_config=self.scan_config,
                allowed_domains=self.safety_config.allowed_domains,
                allow_local=self.allow_local,
                cancel_event=self.cancel_event,
            )
            discovered_pages, out_of_scope_links, stop_reason, max_depth_reached = scanner.discover(
                norm_start,
                scope=effective_scope,
            )

            if stop_reason == ScanStopReason.USER_CANCELLED:
                final_status = RunStatus.INTERRUPTED
                error_summary = "Scan cancelled by user."
            elif stop_reason == ScanStopReason.FATAL_ERROR and not discovered_pages:
                final_status = RunStatus.FAILED
                error_summary = "Scan failed before any page could be discovered."
            else:
                # Generate tests (AI-assisted if configured, otherwise deterministic)
                generated_tests, ai_available, ai_status_msg = generate_scan_tests(
                    pages=discovered_pages,
                    reporter=self.reporter,
                    api_key=self.ai_config.openrouter_api_key,
                    model=self.ai_config.openrouter_model,
                    base_url=self.ai_config.openrouter_base_url,
                    timeout_seconds=float(self.ai_config.openrouter_timeout_seconds),
                    max_tests=self.scan_config.max_tests,
                    use_ai=self.use_ai,
                    http_client=self.http_client,
                    cancel_event=self.cancel_event,
                )

                if stop_reason == ScanStopReason.FATAL_ERROR:
                    # Never execute tests after an unrecoverable browser/CDP failure during discovery
                    test_results = [
                        ScanTestResult(
                            test_id=tc.test_id,
                            title=tc.title,
                            source_page_url=tc.source_page_url,
                            source=tc.source,
                            safety_classification=tc.safety_classification,
                            requires_approval=tc.requires_approval,
                            status=ScanTestStatus.REQUIRES_APPROVAL if tc.requires_approval else ScanTestStatus.NOT_EXECUTED,
                            verification_status=VerificationStatus.NOT_VERIFIED,
                            evidence="Skipped because browser/CDP session failed during discovery.",
                        )
                        for tc in generated_tests
                    ]
                    final_status = RunStatus.FAILED
                    error_summary = "Scan aborted due to unrecoverable browser/CDP failure during discovery."
                elif self.execute_tests and generated_tests and not self.cancel_event.is_set():
                    executor = ScanTestExecutor(
                        engine=self.engine,
                        reporter=self.reporter,
                        start_url=norm_start,
                        scope=effective_scope,
                        safety=self.safety_config,
                        scan_config=self.scan_config,
                        approval_callback=self.approval_callback,
                        allow_local=self.allow_local,
                        cancel_event=self.cancel_event,
                    )
                    test_results = executor.execute_tests(generated_tests, started_monotonic=started_monotonic)
                    if executor.fatal_error:
                        stop_reason = ScanStopReason.FATAL_ERROR
                        final_status = RunStatus.FAILED
                        error_summary = executor.fatal_error
                    else:
                        final_status = RunStatus.INTERRUPTED if self.cancel_event.is_set() else RunStatus.COMPLETED
                else:
                    test_results = [
                        ScanTestResult(
                            test_id=tc.test_id,
                            title=tc.title,
                            source_page_url=tc.source_page_url,
                            source=tc.source,
                            safety_classification=tc.safety_classification,
                            requires_approval=tc.requires_approval,
                            status=ScanTestStatus.REQUIRES_APPROVAL if tc.requires_approval else ScanTestStatus.NOT_EXECUTED,
                            verification_status=VerificationStatus.NOT_VERIFIED,
                            evidence="Discovery-only mode." if not self.execute_tests else "Not executed.",
                        )
                        for tc in generated_tests
                    ]
                    final_status = RunStatus.INTERRUPTED if self.cancel_event.is_set() else RunStatus.COMPLETED

        except KeyboardInterrupt:
            stop_reason = ScanStopReason.USER_CANCELLED
            final_status = RunStatus.INTERRUPTED
            error_summary = "Scan interrupted by user (Ctrl+C)."
        except Exception as exc:
            stop_reason = ScanStopReason.FATAL_ERROR
            final_status = RunStatus.FAILED
            error_summary = sanitize_text(str(exc))
        finally:
            if self.cancel_event.is_set():
                final_status = RunStatus.CANCELLED
            final_status = self.reporter.resolve_final_status(final_status)
            if final_status == RunStatus.CANCELLED:
                stop_reason = ScanStopReason.USER_CANCELLED
                error_summary = "Scan cancelled by user."
            summary_payload = ScanSummary(
                run_id=self.reporter.run_id,
                status=final_status,
                start_url=norm_start,
                scope=effective_scope.value,
                limits={
                    "max_pages": self.scan_config.max_pages,
                    "max_depth": self.scan_config.max_depth,
                    "timeout_seconds": self.scan_config.timeout_seconds,
                    "navigation_timeout_seconds": self.scan_config.navigation_timeout_seconds,
                    "request_pacing_ms": self.scan_config.request_pacing_ms,
                    "max_tests": self.scan_config.max_tests,
                },
                reached={
                    "pages_discovered": len(discovered_pages),
                    "pages_visited": sum(1 for p in discovered_pages if p.visited),
                    "max_depth_reached": max_depth_reached,
                    "links_discovered": sum(len(p.links) for p in discovered_pages),
                    "out_of_scope_links": len(out_of_scope_links),
                    "tests_proposed": len(generated_tests),
                    "tests_executed": sum(
                        1 for tr in test_results
                        if tr.status in (ScanTestStatus.EXECUTED, ScanTestStatus.VERIFIED, ScanTestStatus.FAILED, ScanTestStatus.UNCERTAIN)
                    ),
                    "tests_verified": sum(1 for tr in test_results if tr.status == ScanTestStatus.VERIFIED),
                    "tests_failed": sum(1 for tr in test_results if tr.status == ScanTestStatus.FAILED),
                    "tests_uncertain": sum(1 for tr in test_results if tr.status == ScanTestStatus.UNCERTAIN),
                    "tests_requires_approval": sum(1 for tr in test_results if tr.status == ScanTestStatus.REQUIRES_APPROVAL),
                    "tests_not_executed": sum(1 for tr in test_results if tr.status == ScanTestStatus.NOT_EXECUTED),
                },
                stop_reason=stop_reason,
                ai_available=ai_available,
                ai_status_message=ai_status_msg,
                discovered_pages=discovered_pages,
                out_of_scope_links=out_of_scope_links,
                generated_tests=generated_tests,
                test_results=test_results,
            )
            self.reporter.record.scan_data = summary_payload.model_dump(mode="json")
            self.engine.close(keep_open=keep_open, run_status=final_status, error_summary=error_summary)
            summary_payload.report_paths = dict(self.reporter.record.report_paths)

        return summary_payload

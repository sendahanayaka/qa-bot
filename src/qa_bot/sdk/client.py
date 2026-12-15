"""Reusable Python SDK client delegating directly to QA Bot core services."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.ai.provider import OpenRouterProvider
from qa_bot.browser.engine import BrowserEngine
from qa_bot.config.loader import load_config
from qa_bot.config.settings import QABotConfig
from qa_bot.core.models import ExecutionEvent, RunRecord
from qa_bot.core.run_id import generate_run_id
from qa_bot.core.status import EngineType, EventType, RunStatus
from qa_bot.desktop.agent import DesktopTaskAgent
from qa_bot.desktop.engine import WindowsDesktopEngine
from qa_bot.desktop.ocr import TesseractOCRProvider
from qa_bot.desktop.platform import check_windows_support
from qa_bot.history.db import HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter
from qa_bot.scan.models import CrawlScope
from qa_bot.scan.runner import AutonomousScanOrchestrator
from qa_bot.scan.url_utils import normalize_url, validate_crawl_target
from qa_bot.sdk.models import (
    EvidenceSummary,
    ReportResponse,
    RunExecutionResponse,
    RunInspectionResponse,
    ScanRequest,
    SDKProgressEvent,
    StepSummary,
    TaskRequest,
    WorkflowReplayRequest,
)
from qa_bot.workflows.replayer import WorkflowReplayer
from qa_bot.workflows.store import WorkflowStore, validate_workflow_and_params

ProgressCallback = Callable[[SDKProgressEvent], None]


class SDKValidationError(ValueError):
    """Raised when an SDK request violates input, safety, or path validation rules."""


def _map_event_stage(evt: ExecutionEvent) -> str:
    et = evt.event_type
    if et in (EventType.RUN_STARTED,):
        return "initialization"
    if et in (EventType.BROWSER_LAUNCHED, EventType.PAGE_DISCOVERED, EventType.PAGE_NAVIGATION_STARTED, EventType.PAGE_LOADED):
        return "discovery"
    if et in (EventType.STEP_STARTED, EventType.ACTION_DISPATCHED):
        return "execution"
    if et in (EventType.ACTION_VERIFIED, EventType.VERIFICATION_UNCERTAIN, EventType.VERIFICATION_PERFORMED):
        return "verification"
    if et in (EventType.RECOVERY_ATTEMPTED,):
        return "recovery"
    if et in (EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_INTERRUPTED, EventType.RUN_CANCELLED):
        return "completion"
    return "progress"


def _build_execution_response(
    record: RunRecord,
    *,
    summary: str = "",
    stop_reason: Optional[str] = None,
    scan_reached: Optional[Dict[str, Any]] = None,
) -> RunExecutionResponse:
    record.recalculate_metrics()
    metrics = record.summary_metrics
    ver_counts = dict(metrics.get("verifications", {}))
    steps_out: List[StepSummary] = []
    engine_usage: Dict[str, int] = {}
    failure_categories: Dict[str, int] = {}

    for s in record.steps:
        extra = s.model_extra or {}
        eng = str(extra.get("engine") or ("cdp_browser" if record.browser else "none"))
        engine_usage[eng] = engine_usage.get(eng, 0) + 1
        if s.error_type:
            failure_categories[s.error_type] = failure_categories.get(s.error_type, 0) + 1
        steps_out.append(
            StepSummary(
                step_id=s.step_id,
                action=s.action,
                target=sanitize_text(s.target) if s.target else None,
                engine=eng,
                verification_status=s.verification_status.value,
                duration_ms=s.duration_ms,
                error_type=s.error_type,
                error_message=sanitize_text(s.error_message) if s.error_message else None,
            )
        )

    evidence_out = [
        EvidenceSummary(
            screenshot_id=sh.screenshot_id,
            step_id=sh.step_id,
            label=sanitize_text(sh.label),
            file_path=sh.file_path,
            byte_size=sh.byte_size,
        )
        for sh in record.screenshots
    ]

    return RunExecutionResponse(
        run_id=record.run_id,
        status=record.status,
        duration_ms=record.duration_ms,
        summary=sanitize_text(summary),
        stop_reason=stop_reason,
        steps=steps_out,
        verifications=ver_counts,
        failure_categories=failure_categories,
        error_summary=sanitize_text(record.error_summary) if record.error_summary else None,
        retries_count=int(metrics.get("recoveries_count", 0)),
        engine_usage=engine_usage,
        report_paths=dict(record.report_paths),
        evidence=evidence_out,
        scan_reached=scan_reached,
    )


class QABotClient:
    """High-level Python SDK wrapping QA Bot's shared automation, scanning, and history services."""

    def __init__(
        self,
        *,
        config: Optional[QABotConfig] = None,
        paths: Optional[AppPaths] = None,
        config_file_path: Optional[str] = None,
    ) -> None:
        if config is not None:
            self.config = config
        else:
            self.config, _ = load_config(config_file_path=config_file_path)
        self.paths = paths or AppPaths(base_dir=self.config.data_dir)
        self.paths.ensure_directories()

    def _make_reporter(
        self,
        *,
        emit_terminal: bool = False,
        progress_callback: Optional[ProgressCallback] = None,
        total_hint: Optional[float] = None,
        prefix: str = "browser",
        cancel_event: Optional[threading.Event] = None,
    ) -> RunReporter:
        step_counter = {"n": 0}

        def _on_evt(evt: ExecutionEvent) -> None:
            if not progress_callback:
                return
            if evt.event_type == EventType.STEP_STARTED:
                step_counter["n"] += 1
            progress_callback(
                SDKProgressEvent(
                    run_id=evt.run_id,
                    stage=_map_event_stage(evt),
                    event_type=evt.event_type.value,
                    message=sanitize_text(evt.message or ""),
                    step_id=evt.step_id,
                    progress=float(step_counter["n"]) if step_counter["n"] else None,
                    total=total_hint,
                )
            )

        return RunReporter(
            paths=self.paths,
            run_id=generate_run_id(prefix=prefix),
            emit_terminal=emit_terminal,
            reports_config=self.config.reports,
            progress_callback=_on_evt if progress_callback else None,
            cancel_event=cancel_event,
        )

    def scan(
        self,
        request: ScanRequest,
        *,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> RunExecutionResponse:
        """Run a bounded Autonomous Website Scan using shared WebsiteScanner & Orchestrator."""
        norm_url = normalize_url(request.url) or request.url
        crawl_scope = CrawlScope(request.scope)
        safety_cfg = self.config.safety.model_copy()
        for dom in request.allowed_domains:
            if dom not in safety_cfg.allowed_domains:
                safety_cfg.allowed_domains.append(dom)

        ok, reason = validate_crawl_target(
            norm_url,
            start_url=norm_url,
            scope=crawl_scope,
            allowed_domains=safety_cfg.allowed_domains,
            allow_local=request.allow_local,
        )
        if not ok:
            raise SDKValidationError(reason)

        scan_cfg = self.config.scan.model_copy(
            update={
                "max_pages": request.max_pages,
                "max_depth": request.max_depth,
                "timeout_seconds": request.timeout_seconds,
                "navigation_timeout_seconds": request.navigation_timeout_seconds,
                "scope": crawl_scope.value,
                "max_tests": request.max_tests,
                "execute_safe_tests": request.execute_tests,
            }
        )
        browser_cfg = self.config.browser.model_copy()
        if request.headless is not None:
            browser_cfg.headless = request.headless

        reporter = self._make_reporter(
            progress_callback=progress_callback, total_hint=float(request.max_pages), cancel_event=cancel_event,
        )
        engine = BrowserEngine(paths=self.paths, config=browser_cfg, run_id=reporter.run_id, reporter=reporter)
        orch = AutonomousScanOrchestrator(
            engine=engine,
            reporter=reporter,
            scan_config=scan_cfg,
            safety_config=safety_cfg,
            ai_config=self.config.ai,
            approval_callback=lambda _tc: False,  # Non-interactive SDK denies consequential tests
            allow_local=request.allow_local,
            use_ai=request.use_ai,
            execute_tests=request.execute_tests,
            cancel_event=cancel_event,
        )
        summary = orch.run(url=norm_url, scope=crawl_scope, keep_open=False)
        return _build_execution_response(
            reporter.record,
            summary=f"Scan {summary.status.value}: {summary.reached.get('pages_visited', 0)} pages visited, {len(summary.generated_tests)} tests proposed.",
            stop_reason=summary.stop_reason.value,
            scan_reached=dict(summary.reached),
        )

    def execute_task(
        self,
        request: TaskRequest,
        *,
        progress_callback: Optional[ProgressCallback] = None,
        approval_callback: Optional[Callable[[Any, str], bool]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> RunExecutionResponse:
        """Execute a bounded browser or Windows desktop task using shared TaskGuidedAgent / DesktopTaskAgent."""
        safety_cfg = self.config.safety.model_copy(
            update={
                "max_steps_per_run": request.max_steps,
                "timeout_seconds": request.timeout_seconds,
            }
        )
        for dom in request.allowed_domains:
            if dom not in safety_cfg.allowed_domains:
                safety_cfg.allowed_domains.append(dom)

        safe_url: Optional[str] = None
        if request.mode == "browser":
            if not request.url:
                raise SDKValidationError("Browser task mode requires 'url'.")
            safe_url = validate_safe_url(
                request.url,
                allowed_domains=safety_cfg.allowed_domains,
                allow_local=request.allow_local,
            )
        elif not request.window_title and request.window_handle is None:
            raise SDKValidationError("Desktop task mode requires 'window_title' or 'window_handle'.")

        provider = OpenRouterProvider(
            api_key=self.config.ai.openrouter_api_key,
            model=self.config.ai.openrouter_model,
            base_url=self.config.ai.openrouter_base_url,
            timeout_seconds=float(self.config.ai.openrouter_timeout_seconds),
        )
        effective_approval = approval_callback or (lambda _a, _t: bool(request.approve_consequential))

        reporter = self._make_reporter(
            progress_callback=progress_callback,
            total_hint=float(request.max_steps),
            prefix="desktop" if request.mode == "desktop" else "browser",
            cancel_event=cancel_event,
        )

        if request.mode == "browser":
            assert safe_url is not None
            browser_cfg = self.config.browser.model_copy()
            if request.headless is not None:
                browser_cfg.headless = request.headless
            if request.browser_channel:
                browser_cfg.channel = request.browser_channel
            engine = BrowserEngine(paths=self.paths, config=browser_cfg, run_id=reporter.run_id, reporter=reporter)
            try:
                agent = TaskGuidedAgent(
                    engine=engine,
                    provider=provider,
                    safety=safety_cfg,
                    reporter=reporter,
                    approval_callback=effective_approval,
                    allow_local=request.allow_local,
                    cancel_event=cancel_event,
                )
                res = agent.run(
                    url=safe_url, goal=request.goal, max_steps=request.max_steps,
                    timeout_seconds=request.timeout_seconds,
                )
                return _build_execution_response(
                    reporter.record,
                    summary=res.summary,
                    stop_reason=getattr(res, "stop_reason", None),
                )
            finally:
                engine.close(keep_open=False, run_status=reporter.record.status)

        # Desktop mode
        if not request.window_title and request.window_handle is None:
            raise SDKValidationError("Desktop task mode requires 'window_title' or 'window_handle'.")
        check_windows_support(require_pywinauto=True)
        desktop_cfg = self.config.desktop.model_copy()
        if request.desktop_backend:
            desktop_cfg.backend = request.desktop_backend
        if request.ocr_enabled is not None:
            desktop_cfg.ocr_enabled = request.ocr_enabled

        reporter.start_run(
            initial_url=request.window_title or (f"hwnd:{request.window_handle}" if request.window_handle else "desktop")
        )
        reporter.emit_event(
            EventType.LOG_EMITTED,
            f"Initializing Windows desktop backend ({desktop_cfg.backend})...",
            terminal_tag="DESKTOP",
        )
        try:
            d_engine = WindowsDesktopEngine(
                paths=self.paths,
                config=desktop_cfg,
                run_id=reporter.run_id,
                reporter=reporter,
            )
            resolved_title = self._resolve_or_launch_desktop_target(
                d_engine,
                window_title=request.window_title,
                window_handle=request.window_handle,
                allowed_apps=safety_cfg.allowed_apps,
                cancel_event=cancel_event,
            )
            router = HybridEngineRouter(
                desktop_engine=d_engine,
                ocr_provider=TesseractOCRProvider(tesseract_cmd=desktop_cfg.tesseract_cmd),
                desktop_config=desktop_cfg,
                reporter=reporter,
            )
            d_agent = DesktopTaskAgent(
                desktop_engine=d_engine,
                router=router,
                provider=provider,
                safety=safety_cfg,
                reporter=reporter,
                approval_callback=effective_approval,
                cancel_event=cancel_event,
            )
            res_d = d_agent.run(
                goal=request.goal,
                window_title=resolved_title,
                window_handle=request.window_handle,
                max_steps=request.max_steps,
                timeout_seconds=float(request.timeout_seconds),
            )
            return _build_execution_response(reporter.record, summary=res_d.summary)
        except Exception as exc:
            if reporter.record.status == RunStatus.RUNNING:
                reporter.finalize(status=RunStatus.FAILED, error_summary=sanitize_text(str(exc)))
            if reporter.record.status == RunStatus.CANCELLED:
                return _build_execution_response(reporter.record, summary=reporter.record.error_summary or "")
            raise

    @staticmethod
    def _resolve_or_launch_desktop_target(
        d_engine: WindowsDesktopEngine,
        *,
        window_title: Optional[str],
        window_handle: Optional[int],
        allowed_apps: List[str],
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Resolve an open desktop window, or safely launch a local executable if not already open."""
        if window_handle is not None or not window_title:
            return window_title

        cleaned = re.sub(r"^(?:open|launch|start)\s+(?:windows\s+)?", "", window_title.strip(), flags=re.IGNORECASE).strip()
        candidates = [window_title.strip()]
        if cleaned and cleaned.lower() != window_title.strip().lower():
            candidates.append(cleaned)

        for cand in candidates:
            if cancel_event and cancel_event.is_set():
                raise SDKValidationError("Desktop startup cancelled by user.")
            try:
                win = d_engine.select_window(title=cand)
                return win.title or cand
            except Exception:
                continue

        # Attempt safe non-shell launch only when cleaned token is a clean executable name
        if cancel_event and cancel_event.is_set():
            raise SDKValidationError("Desktop startup cancelled by user.")
        launched = False
        if cleaned and re.fullmatch(r"[A-Za-z0-9._-]+", cleaned):
            exe = shutil.which(cleaned) or shutil.which(f"{cleaned}.exe")
            if exe:
                exe_name = Path(exe).name.lower()
                if allowed_apps and exe_name not in [a.lower() for a in allowed_apps]:
                    raise SDKValidationError(f"Application '{exe_name}' is not in safety.allowed_apps.")
                subprocess.Popen([exe], shell=False)
                launched = True

        # Fallback: dynamically discover installed Windows Start Menu / UWP apps via Get-StartApps
        if not launched and cleaned:
            app_entry = QABotClient._find_start_app(cleaned)
            if cancel_event and cancel_event.is_set():
                raise SDKValidationError("Desktop startup cancelled by user.")
            if app_entry:
                app_name, app_id = app_entry
                if allowed_apps and app_name.lower() not in [a.lower() for a in allowed_apps]:
                    raise SDKValidationError(f"Application '{app_name}' is not in safety.allowed_apps.")
                if re.fullmatch(r"[A-Za-z0-9._!\\{}\-\s()]+", app_id):
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], shell=False)
                    launched = True

        if launched:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if cancel_event and cancel_event.is_set():
                    raise SDKValidationError("Desktop startup cancelled by user.")
                if cancel_event:
                    if cancel_event.wait(0.3):
                        raise SDKValidationError("Desktop startup cancelled by user.")
                else:
                    time.sleep(0.3)
                for cand in candidates:
                    try:
                        win = d_engine.select_window(title=cand)
                        return win.title or cand
                    except Exception:
                        continue

        return cleaned or window_title

    @staticmethod
    def _find_start_app(app_query: str) -> Optional[tuple[str, str]]:
        """Dynamically query Windows Start Menu apps (Get-StartApps) by display name."""
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json",
                ],
                capture_output=True,
                text=True,
                timeout=8.0,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            raw = json.loads(proc.stdout)
            entries = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        except Exception:
            return None

        needle = app_query.strip().lower()
        exact: Optional[tuple[str, str]] = None
        partial: Optional[tuple[str, str]] = None
        for item in entries:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if not name or not app_id:
                continue
            nl = name.lower()
            if nl == needle:
                exact = (name, app_id)
                break
            if needle in nl and partial is None:
                partial = (name, app_id)
        return exact or partial

    def replay_workflow(
        self,
        request: WorkflowReplayRequest,
        *,
        progress_callback: Optional[ProgressCallback] = None,
        approval_callback: Optional[Callable[[Any, str], bool]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> RunExecutionResponse:
        """Validate and replay a saved workflow via shared WorkflowReplayer."""
        store = WorkflowStore(self.paths.workflows_dir)
        wf = store.load(request.workflow_id)
        safety_cfg = self.config.safety.model_copy()
        if request.timeout_seconds is not None:
            safety_cfg.timeout_seconds = request.timeout_seconds
        for dom in request.allowed_domains:
            if dom not in safety_cfg.allowed_domains:
                safety_cfg.allowed_domains.append(dom)

        validate_workflow_and_params(
            wf,
            request.params,
            allow_local=request.allow_local,
            allowed_domains=safety_cfg.allowed_domains,
        )

        reporter = self._make_reporter(
            progress_callback=progress_callback, total_hint=float(len(wf.steps)), cancel_event=cancel_event,
        )
        needs_browser = any(s.engine == EngineType.CDP_BROWSER for s in wf.steps)
        needs_desktop = any(s.engine == EngineType.WINDOWS_DESKTOP for s in wf.steps)

        browser_engine: Optional[BrowserEngine] = None
        desktop_engine: Optional[WindowsDesktopEngine] = None
        if needs_browser:
            b_cfg = self.config.browser.model_copy()
            if request.headless is not None:
                b_cfg.headless = request.headless
            browser_engine = BrowserEngine(paths=self.paths, config=b_cfg, run_id=reporter.run_id, reporter=reporter)
        try:
            if browser_engine is not None and not (cancel_event and cancel_event.is_set()):
                browser_engine.start(initial_url="about:blank")
            if needs_desktop and not (cancel_event and cancel_event.is_set()):
                desktop_engine = WindowsDesktopEngine(
                    paths=self.paths, config=self.config.desktop, run_id=reporter.run_id, reporter=reporter,
                )
            replayer = WorkflowReplayer(
                reporter=reporter,
                safety=safety_cfg,
                browser_engine=browser_engine,
                desktop_engine=desktop_engine,
                approval_callback=approval_callback or (lambda _s, _t: bool(request.approve_consequential)),
                intervention_callback=lambda _s, _r: False,
                allow_local=request.allow_local,
                cancel_event=cancel_event,
            )
            res = replayer.replay(wf, request.params)
            return _build_execution_response(reporter.record, summary=res.summary)
        except Exception as exc:
            if reporter.record.status == RunStatus.RUNNING:
                reporter.finalize(status=RunStatus.FAILED, error_summary=sanitize_text(str(exc)))
            if reporter.record.status == RunStatus.CANCELLED:
                return _build_execution_response(reporter.record, summary=reporter.record.error_summary or "")
            raise
        finally:
            if browser_engine is not None:
                browser_engine.close(keep_open=False, run_status=reporter.record.status)

    def inspect_run(self, run_id: str) -> RunInspectionResponse:
        """Inspect a persisted run from SQLite history (with run.json fallback)."""
        self.paths.resolve_run_dir_safe(run_id)
        store = HistoryStore(self.paths.history_db_path)
        detail = store.get_run(run_id)
        if detail:
            r = detail["run"]
            steps = [
                StepSummary(
                    step_id=s["step_id"],
                    action=s["action"],
                    target=sanitize_text(s["target"]) if s.get("target") else None,
                    engine=s.get("engine") or "none",
                    verification_status=s["verification_status"],
                    duration_ms=s.get("duration_ms"),
                    error_type=s.get("error_type"),
                    error_message=sanitize_text(s["error_message"]) if s.get("error_message") else None,
                )
                for s in detail["steps"]
            ]
            eng_usage: Dict[str, int] = {}
            fail_cats: Dict[str, int] = {}
            for s in steps:
                eng_usage[s.engine] = eng_usage.get(s.engine, 0) + 1
                if s.error_type:
                    fail_cats[s.error_type] = fail_cats.get(s.error_type, 0) + 1
            evidence = [
                EvidenceSummary(
                    screenshot_id=ev.get("screenshot_id"),
                    step_id=ev.get("step_id"),
                    label=sanitize_text(ev["label"]),
                    file_path=ev["file_path"],
                    byte_size=int(ev.get("byte_size") or 0),
                )
                for ev in detail["evidence"]
            ]
            report_paths = json.loads(r["report_paths_json"]) if r.get("report_paths_json") else {}
            return RunInspectionResponse(
                run_id=r["run_id"],
                status=r["status"],
                execution_mode=r.get("execution_mode") or "standard",
                workflow_id=r.get("workflow_id"),
                started_at=r["started_at"],
                ended_at=r.get("ended_at"),
                duration_ms=r.get("duration_ms"),
                initial_url=r.get("initial_url"),
                final_url=r.get("final_url"),
                error_summary=r.get("error_summary"),
                retries_count=int(r.get("retries_count") or 0),
                verifications={
                    "verified": int(r.get("verified_steps") or 0),
                    "failed": int(r.get("failed_verifications") or 0),
                    "uncertain": int(r.get("uncertain_steps") or 0),
                    "not_verified": int(r.get("not_verified_steps") or 0),
                },
                failure_categories=fail_cats,
                engine_usage=eng_usage,
                steps=steps,
                evidence=evidence,
                report_paths=report_paths,
            )

        run_json = self.paths.get_run_json_path(run_id)
        if not run_json.is_file():
            raise FileNotFoundError(f"Run '{run_id}' not found in SQLite history or runs directory.")
        record = RunRecord.model_validate_json(run_json.read_text(encoding="utf-8"))
        exec_resp = _build_execution_response(record)
        return RunInspectionResponse(
            run_id=record.run_id,
            status=record.status.value,
            started_at=record.started_at.isoformat(),
            ended_at=record.ended_at.isoformat() if record.ended_at else None,
            duration_ms=record.duration_ms,
            initial_url=record.initial_url,
            final_url=record.final_url,
            error_summary=exec_resp.error_summary,
            retries_count=exec_resp.retries_count,
            verifications=exec_resp.verifications,
            failure_categories=exec_resp.failure_categories,
            engine_usage=exec_resp.engine_usage,
            steps=exec_resp.steps,
            evidence=exec_resp.evidence,
            report_paths=exec_resp.report_paths,
        )

    def get_report(self, run_id: str, report_format: str = "json") -> ReportResponse:
        """Return sanitized report data or reference strictly for a valid QA Bot run."""
        self.paths.resolve_run_dir_safe(run_id)
        fmt = report_format.strip().lower()
        if fmt not in ("json", "html", "run"):
            raise SDKValidationError(f"Unsupported report format '{report_format}'. Allowed: json, html, run.")

        if fmt == "json":
            path = self.paths.get_run_report_json_path(run_id)
        elif fmt == "html":
            path = self.paths.get_run_report_html_path(run_id)
        else:
            path = self.paths.get_run_json_path(run_id)

        if not path.is_file():
            raise FileNotFoundError(f"Report ({fmt}) not found for run '{run_id}'.")

        raw_text = path.read_text(encoding="utf-8")
        if fmt in ("json", "run"):
            parsed = sanitize_dict(json.loads(raw_text))
            return ReportResponse(run_id=run_id, format=fmt, file_path=str(path), data=parsed)

        return ReportResponse(
            run_id=run_id,
            format="html",
            file_path=str(path),
            content=sanitize_text(raw_text),
        )

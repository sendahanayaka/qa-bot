"""Event pipeline, incremental artifact persistence, and live terminal progress."""

from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Event
from typing import Any, Callable, Dict, Optional
import click

from qa_bot.config.settings import ReportsConfig
from qa_bot.core.cancellation import RunCancellation
from qa_bot.core.models import ExecutionEvent, RunRecord, ScreenshotRecord, StepRecord
from qa_bot.core.run_id import generate_run_id
from qa_bot.core.status import EventType, RunStatus, StepStatus, VerificationStatus
from qa_bot.logging.setup import get_logger
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.generators import (
    atomic_write_text,
    generate_html_report,
    generate_json_report,
)
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text

logger = get_logger("reporting")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RunReporter:
    """Manages run lifecycle events, incremental persistence, live progress, and final reports."""

    def __init__(
        self,
        paths: AppPaths,
        run_id: Optional[str] = None,
        emit_terminal: bool = True,
        reports_config: Optional[ReportsConfig] = None,
        record: Optional[RunRecord] = None,
        progress_callback: Optional[Callable[[ExecutionEvent], None]] = None,
        cancel_event: Optional[Event] = None,
    ) -> None:
        self.paths = paths
        self.run_id = run_id or (record.run_id if record else generate_run_id(prefix="browser"))
        self.emit_terminal = emit_terminal
        self.reports_config = reports_config or ReportsConfig()
        self.progress_callback = progress_callback
        self.cancel_event = cancel_event

        self.run_dir = self.paths.get_run_dir(self.run_id, create=True)
        self.run_json_path = self.paths.get_run_json_path(self.run_id)
        self.events_path = self.paths.get_run_events_path(self.run_id)

        self.record = record or RunRecord(run_id=self.run_id, status=RunStatus.RUNNING)
        self._step_seq = len(self.record.steps)
        self._finalized = False

    @classmethod
    def resume(
        cls,
        run_id: str,
        paths: AppPaths,
        emit_terminal: bool = True,
        reports_config: Optional[ReportsConfig] = None,
    ) -> "RunReporter":
        """Load an existing RunRecord from run.json if present, or start a new one."""
        run_json = paths.get_run_json_path(run_id)
        record: Optional[RunRecord] = None
        if run_json.is_file():
            try:
                data = json.loads(run_json.read_text(encoding="utf-8"))
                record = RunRecord.model_validate(data)
            except Exception as exc:
                logger.warning("Could not load existing run.json for %s: %s", run_id, exc)
        reporter = cls(
            paths=paths,
            run_id=run_id,
            emit_terminal=emit_terminal,
            reports_config=reports_config,
            record=record,
        )
        if record is None:
            reporter.save_run_record()
        return reporter

    def _print_progress(self, tag: str, message: str, is_error: bool = False) -> None:
        """Emit sanitized, concise live terminal progress."""
        if not self.emit_terminal:
            return
        safe_msg = sanitize_text(message)
        click.echo(f"[{tag}] {safe_msg}", err=is_error)

    def save_run_record(self) -> None:
        """Persist current RunRecord atomically to run.json."""
        self.record.recalculate_metrics()
        raw = self.record.model_dump(mode="json")
        sanitized = sanitize_dict(raw)
        atomic_write_text(self.run_json_path, json.dumps(sanitized, indent=2, ensure_ascii=False))

    def emit_event(
        self,
        event_type: EventType,
        message: str,
        step_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        terminal_tag: Optional[str] = None,
        is_error: bool = False,
    ) -> ExecutionEvent:
        """Record a sanitized ExecutionEvent incrementally to events.jsonl and RunRecord."""
        safe_msg = sanitize_text(message)
        safe_payload = sanitize_dict(payload or {})
        evt = ExecutionEvent(
            run_id=self.run_id,
            event_type=event_type,
            step_id=step_id,
            message=safe_msg,
            payload=safe_payload,
        )
        self.record.events.append(evt)

        # Append incrementally to events.jsonl so crashes preserve history
        line = json.dumps(evt.model_dump(mode="json"), ensure_ascii=False)
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()

        if terminal_tag:
            self._print_progress(terminal_tag, safe_msg, is_error=is_error)

        if self.progress_callback is not None:
            try:
                self.progress_callback(evt)
            except Exception as exc:
                logger.debug("Progress callback error ignored: %s", exc)

        return evt

    def start_run(self, initial_url: Optional[str] = None) -> None:
        """Mark run started and persist initial run.json."""
        if initial_url and not self.record.initial_url:
            self.record.initial_url = sanitize_text(initial_url)
        self.record.status = RunStatus.RUNNING
        run_kind = "desktop" if self.run_id.startswith("desktop_") else "browser"
        self.emit_event(
            EventType.RUN_STARTED,
            f"Starting {run_kind} run: {self.run_id}",
            payload={"initial_url": self.record.initial_url},
            terminal_tag="RUN",
        )
        self.save_run_record()

    def record_browser_launched(self, channel: str, pid: int, port: int, headless: bool) -> None:
        """Record browser launch details and emit BROWSER_LAUNCHED event."""
        self.record.browser = {
            "channel": channel,
            "pid": pid,
            "port": port,
            "headless": headless,
        }
        mode = "headless" if headless else "headed"
        self.emit_event(
            EventType.BROWSER_LAUNCHED,
            f"{channel.capitalize()} launched successfully ({mode}, PID {pid}, port {port})",
            payload=self.record.browser,
            terminal_tag="BROWSER",
        )
        self.save_run_record()

    def next_step_id(self) -> str:
        """Generate sequential step ID (step_001, step_002, ...)."""
        self._step_seq += 1
        return f"step_{self._step_seq:03d}"

    def record_step(self, step: StepRecord) -> StepRecord:
        """Sanitize and persist a completed/failed/uncertain StepRecord."""
        step.target = sanitize_text(step.target) if step.target else None
        step.page_url = sanitize_text(step.page_url) if step.page_url else None
        step.verification_evidence = sanitize_text(step.verification_evidence) if step.verification_evidence else None
        step.error_message = sanitize_text(step.error_message) if step.error_message else None

        if step.page_url:
            if not self.record.initial_url:
                self.record.initial_url = step.page_url
            self.record.final_url = step.page_url

        self.record.steps.append(step)
        self.save_run_record()
        return step

    def register_screenshot(
        self,
        file_path: Path | str,
        label: str,
        full_page: bool = False,
        byte_size: int = 0,
        step_id: Optional[str] = None,
        page_url: Optional[str] = None,
    ) -> ScreenshotRecord:
        """Register a locally captured screenshot using a run-relative path."""
        abs_path = Path(file_path).resolve()
        try:
            rel_path = str(abs_path.relative_to(self.run_dir.resolve())).replace("\\", "/")
        except ValueError:
            rel_path = str(abs_path).replace("\\", "/")

        evt = self.emit_event(
            EventType.SCREENSHOT_CAPTURED,
            f"Screenshot saved: {abs_path.name}",
            step_id=step_id,
            payload={"file_path": rel_path, "full_page": full_page, "byte_size": byte_size},
            terminal_tag="EVIDENCE",
        )

        shot = ScreenshotRecord(
            run_id=self.run_id,
            step_id=step_id,
            event_id=evt.event_id,
            label=label,
            file_path=rel_path,
            full_page=full_page,
            byte_size=byte_size,
            page_url=sanitize_text(page_url) if page_url else None,
        )
        self.record.screenshots.append(shot)
        self.save_run_record()
        return shot

    def record_warning(self, message: str, step_id: Optional[str] = None) -> None:
        self.emit_event(
            EventType.WARNING_GENERATED,
            message,
            step_id=step_id,
            terminal_tag="WARNING",
        )
        self.save_run_record()

    def record_recovery(self, message: str, step_id: Optional[str] = None) -> None:
        self.emit_event(
            EventType.RECOVERY_ATTEMPTED,
            message,
            step_id=step_id,
            terminal_tag="RECOVERY",
        )
        self.save_run_record()

    def resolve_final_status(self, status: RunStatus) -> RunStatus:
        event = self.cancel_event
        if isinstance(event, RunCancellation):
            return event.finalize(status)
        if event is not None and event.is_set():
            return RunStatus.CANCELLED
        return status

    def finalize(
        self,
        status: RunStatus = RunStatus.COMPLETED,
        final_url: Optional[str] = None,
        error_summary: Optional[str] = None,
    ) -> Dict[str, str]:
        """Finalize run status, emit terminal run event, and generate JSON/HTML reports."""
        status = self.resolve_final_status(status)
        if self._finalized and self.record.status == status:
            return dict(self.record.report_paths)
        if status == RunStatus.CANCELLED:
            error_summary = "Run cancelled by user or caller."

        ended_at = _utc_now()
        self.record.ended_at = ended_at
        if self.record.started_at:
            delta = (ended_at - self.record.started_at).total_seconds() * 1000.0
            self.record.duration_ms = round(max(0.0, delta), 2)

        self.record.status = status
        if final_url:
            self.record.final_url = sanitize_text(final_url)
        if error_summary:
            self.record.error_summary = sanitize_text(error_summary)

        if status == RunStatus.COMPLETED:
            self.emit_event(EventType.RUN_COMPLETED, "Completed", terminal_tag="RUN")
        elif status == RunStatus.CANCELLED:
            self.emit_event(EventType.RUN_CANCELLED, error_summary, terminal_tag="RUN")
        elif status == RunStatus.INTERRUPTED:
            self.emit_event(
                EventType.RUN_INTERRUPTED,
                error_summary or "Run interrupted by user.",
                terminal_tag="RUN",
                is_error=True,
            )
        else:
            self.emit_event(
                EventType.RUN_FAILED,
                error_summary or "Run failed.",
                terminal_tag="RUN",
                is_error=True,
            )

        report_paths: Dict[str, str] = {}
        if self.reports_config.generate_json:
            json_path = self.paths.get_run_report_json_path(self.run_id)
            generate_json_report(self.record, json_path)
            report_paths["json"] = str(json_path)

        if self.reports_config.generate_html:
            html_path = self.paths.get_run_report_html_path(self.run_id)
            generate_html_report(self.record, self.run_dir, html_path)
            report_paths["html"] = str(html_path)

        self.record.report_paths = report_paths
        self.save_run_record()

        # Persist run history to SQLite non-fatally
        try:
            from qa_bot.history.db import HistoryStore

            HistoryStore(self.paths.history_db_path).save_run(self.record)
        except Exception as exc:
            logger.warning("Failed to persist run '%s' to SQLite history: %s", self.run_id, exc)

        self._finalized = True
        return report_paths

"""Core data models for QA Bot execution, reporting, and events.

These models are designed to be reusable by future browser, desktop, AI,
reporting, SDK, and MCP components without modification.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field

from qa_bot.core.run_id import generate_run_id
from qa_bot.core.status import (
    EngineType,
    EventType,
    ExecutionMode,
    FailureCategory,
    RunStatus,
    StepStatus,
    VerificationStatus,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


SCHEMA_VERSION = "1.0.0"


class EvidenceReference(BaseModel):
    """Reference to locally saved artifact evidence such as screenshots or DOM snapshots."""

    model_config = ConfigDict(extra="allow")

    evidence_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    evidence_type: str = Field(..., description="e.g. screenshot, dom_snapshot, text_diff, log")
    file_path: str = Field(..., description="Absolute or relative local file path to evidence")
    description: Optional[str] = None
    captured_at: datetime = Field(default_factory=_utc_now)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RunMetadata(BaseModel):
    """Metadata describing the target, environment, and initiation parameters of a run."""

    model_config = ConfigDict(extra="allow")

    run_id: str = Field(default_factory=generate_run_id)
    mode: ExecutionMode = ExecutionMode.AUTONOMOUS_SCAN
    target_url: Optional[str] = None
    target_app: Optional[str] = None
    task_goal: Optional[str] = None
    created_at: datetime = Field(default_factory=_utc_now)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    tags: Dict[str, str] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class StepResult(BaseModel):
    """Result of an individual action or verification step."""

    model_config = ConfigDict(extra="allow")

    step_id: str = Field(default_factory=lambda: f"step_{uuid.uuid4().hex[:8]}")
    step_number: int = 1
    action_type: str = Field(..., description="e.g. navigate, click, type, verify, scroll")
    description: str = ""
    status: StepStatus = StepStatus.PENDING
    engine: EngineType = EngineType.NONE
    target: Optional[str] = None
    expected_outcome: Optional[str] = None
    observed_outcome: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_notes: Optional[str] = None
    failure_category: Optional[FailureCategory] = None
    error_message: Optional[str] = None
    evidence: List[EvidenceReference] = Field(default_factory=list)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    duration_ms: Optional[float] = None


class RunResult(BaseModel):
    """Aggregated execution result of a complete QA Bot run."""

    model_config = ConfigDict(extra="allow")

    run_id: str
    status: RunStatus = RunStatus.PENDING
    metadata: RunMetadata
    steps: List[StepResult] = Field(default_factory=list)
    total_steps: int = 0
    passed_steps: int = 0
    failed_steps: int = 0
    skipped_steps: int = 0
    verifications_summary: Dict[str, int] = Field(default_factory=dict)
    report_paths: Dict[str, str] = Field(default_factory=dict)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    duration_ms: Optional[float] = None
    summary: Optional[str] = None
    error_message: Optional[str] = None

    def recalculate_metrics(self) -> None:
        """Update metrics based on contained steps."""
        self.total_steps = len(self.steps)
        self.passed_steps = sum(1 for s in self.steps if s.status == StepStatus.COMPLETED)
        self.failed_steps = sum(1 for s in self.steps if s.status == StepStatus.FAILED)
        self.skipped_steps = sum(1 for s in self.steps if s.status == StepStatus.SKIPPED)

        v_counts: Dict[str, int] = {
            VerificationStatus.VERIFIED.value: 0,
            VerificationStatus.FAILED.value: 0,
            VerificationStatus.UNCERTAIN.value: 0,
            VerificationStatus.NOT_VERIFIED.value: 0,
        }
        for s in self.steps:
            val = s.verification_status.value
            v_counts[val] = v_counts.get(val, 0) + 1
        self.verifications_summary = v_counts


class ExecutionEvent(BaseModel):
    """Structured event emitted during execution for logging, streaming, and audit trails."""

    model_config = ConfigDict(extra="allow")

    event_id: str = Field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:10]}")
    run_id: str
    timestamp: datetime = Field(default_factory=_utc_now)
    event_type: EventType
    step_id: Optional[str] = None
    message: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)


class ScreenshotRecord(BaseModel):
    """Metadata for a locally stored screenshot associated with a run and optional step/event."""

    model_config = ConfigDict(extra="allow")

    screenshot_id: str = Field(default_factory=lambda: f"shot_{uuid.uuid4().hex[:10]}")
    run_id: str
    step_id: Optional[str] = None
    event_id: Optional[str] = None
    label: str = "screenshot"
    file_path: str = Field(..., description="Path relative to run directory (e.g. screenshots/foo.png)")
    full_page: bool = False
    byte_size: int = 0
    captured_at: datetime = Field(default_factory=_utc_now)
    page_url: Optional[str] = None


class StepRecord(BaseModel):
    """Consistent structured record for an individual execution step."""

    model_config = ConfigDict(extra="allow")

    run_id: str
    step_id: str = Field(default_factory=lambda: f"step_{uuid.uuid4().hex[:8]}")
    timestamp: datetime = Field(default_factory=_utc_now)
    action: str
    target: Optional[str] = None
    page_url: Optional[str] = None
    status: StepStatus = StepStatus.PENDING
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_evidence: Optional[str] = None
    duration_ms: Optional[float] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    screenshot_references: List[str] = Field(default_factory=list)


class RunRecord(BaseModel):
    """Versioned, machine-readable record of a complete or partial QA Bot execution run."""

    model_config = ConfigDict(extra="allow")

    run_id: str = Field(default_factory=generate_run_id)
    schema_version: str = SCHEMA_VERSION
    started_at: datetime = Field(default_factory=_utc_now)
    ended_at: Optional[datetime] = None
    duration_ms: Optional[float] = None
    status: RunStatus = RunStatus.RUNNING
    initial_url: Optional[str] = None
    final_url: Optional[str] = None
    browser: Dict[str, Any] = Field(default_factory=dict)
    steps: List[StepRecord] = Field(default_factory=list)
    events: List[ExecutionEvent] = Field(default_factory=list)
    screenshots: List[ScreenshotRecord] = Field(default_factory=list)
    report_paths: Dict[str, str] = Field(default_factory=dict)
    error_summary: Optional[str] = None
    summary_metrics: Dict[str, Any] = Field(default_factory=dict)
    scan_data: Optional[Dict[str, Any]] = None

    def recalculate_metrics(self) -> None:
        """Compute summary metrics from recorded steps, events, and screenshots."""
        total_steps = len(self.steps)
        completed_steps = sum(1 for s in self.steps if s.status == StepStatus.COMPLETED)
        failed_steps = sum(1 for s in self.steps if s.status == StepStatus.FAILED)
        skipped_steps = sum(1 for s in self.steps if s.status == StepStatus.SKIPPED)

        verifications: Dict[str, int] = {
            VerificationStatus.VERIFIED.value: 0,
            VerificationStatus.FAILED.value: 0,
            VerificationStatus.UNCERTAIN.value: 0,
            VerificationStatus.NOT_VERIFIED.value: 0,
        }
        for s in self.steps:
            val = s.verification_status.value
            verifications[val] = verifications.get(val, 0) + 1

        warnings_count = sum(1 for e in self.events if e.event_type == EventType.WARNING_GENERATED)
        recoveries_count = sum(1 for e in self.events if e.event_type == EventType.RECOVERY_ATTEMPTED)

        self.summary_metrics = {
            "total_steps": total_steps,
            "completed_steps": completed_steps,
            "failed_steps": failed_steps,
            "skipped_steps": skipped_steps,
            "verifications": verifications,
            "total_events": len(self.events),
            "total_screenshots": len(self.screenshots),
            "warnings_count": warnings_count,
            "recoveries_count": recoveries_count,
        }

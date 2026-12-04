"""Typed Pydantic request and response models for the QA Bot Python SDK."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

from qa_bot.core.status import RunStatus


class SDKProgressEvent(BaseModel):
    """Structured progress notification emitted during SDK execution."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    stage: str
    event_type: str
    message: str
    step_id: Optional[str] = None
    progress: Optional[float] = None
    total: Optional[float] = None


class ScanRequest(BaseModel):
    """Validated request to run a bounded Autonomous Website Scan."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=1, max_length=2048)
    max_pages: int = Field(default=10, ge=1, le=50)
    max_depth: int = Field(default=2, ge=0, le=5)
    timeout_seconds: int = Field(default=120, ge=5, le=600)
    navigation_timeout_seconds: int = Field(default=20, ge=3, le=60)
    scope: Literal["same-origin", "allowlist"] = "same-origin"
    allowed_domains: List[str] = Field(default_factory=list)
    allow_local: bool = False
    use_ai: bool = True
    execute_tests: bool = True
    max_tests: int = Field(default=15, ge=0, le=50)
    headless: Optional[bool] = None


class TaskRequest(BaseModel):
    """Validated request to execute a bounded browser or Windows desktop task."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["browser", "desktop"] = "browser"
    url: Optional[str] = Field(default=None, max_length=2048)
    window_title: Optional[str] = Field(default=None, max_length=256)
    window_handle: Optional[int] = None
    max_steps: int = Field(default=15, ge=1, le=50)
    timeout_seconds: int = Field(default=180, ge=5, le=600)
    allowed_domains: List[str] = Field(default_factory=list)
    allow_local: bool = False
    headless: Optional[bool] = None
    browser_channel: Optional[str] = None
    desktop_backend: Optional[str] = None
    ocr_enabled: Optional[bool] = None
    approve_consequential: bool = False


class WorkflowReplayRequest(BaseModel):
    """Validated request to replay a saved workflow template."""

    model_config = ConfigDict(extra="forbid")

    workflow_id: str = Field(..., min_length=1, max_length=128)
    params: Dict[str, Any] = Field(default_factory=dict)
    allowed_domains: List[str] = Field(default_factory=list)
    allow_local: bool = False
    headless: Optional[bool] = None
    browser_channel: Optional[str] = None
    desktop_backend: Optional[str] = None
    ocr_enabled: Optional[bool] = None
    approve_consequential: bool = False
    timeout_seconds: Optional[int] = Field(default=None, ge=5, le=600)


class StepSummary(BaseModel):
    """Sanitized summary of an individual executed step."""

    model_config = ConfigDict(extra="ignore")

    step_id: str
    action: str
    target: Optional[str] = None
    engine: str = "none"
    verification_status: str
    duration_ms: Optional[float] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None


class EvidenceSummary(BaseModel):
    """Validated reference to a locally persisted screenshot or evidence item."""

    model_config = ConfigDict(extra="ignore")

    screenshot_id: Optional[str] = None
    step_id: Optional[str] = None
    label: str
    file_path: str
    byte_size: int = 0


class RunExecutionResponse(BaseModel):
    """Consistent structured result returned by SDK/MCP execution methods."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    status: RunStatus
    duration_ms: Optional[float] = None
    summary: str = ""
    stop_reason: Optional[str] = None
    steps: List[StepSummary] = Field(default_factory=list)
    verifications: Dict[str, int] = Field(default_factory=dict)
    failure_categories: Dict[str, int] = Field(default_factory=dict)
    error_summary: Optional[str] = None
    retries_count: int = 0
    engine_usage: Dict[str, int] = Field(default_factory=dict)
    report_paths: Dict[str, str] = Field(default_factory=dict)
    evidence: List[EvidenceSummary] = Field(default_factory=list)
    scan_reached: Optional[Dict[str, Any]] = None


class RunInspectionResponse(BaseModel):
    """Detailed structured inspection of a persisted or finalized run."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    status: str
    execution_mode: str = "standard"
    workflow_id: Optional[str] = None
    started_at: str
    ended_at: Optional[str] = None
    duration_ms: Optional[float] = None
    initial_url: Optional[str] = None
    final_url: Optional[str] = None
    error_summary: Optional[str] = None
    retries_count: int = 0
    verifications: Dict[str, int] = Field(default_factory=dict)
    failure_categories: Dict[str, int] = Field(default_factory=dict)
    engine_usage: Dict[str, int] = Field(default_factory=dict)
    steps: List[StepSummary] = Field(default_factory=list)
    evidence: List[EvidenceSummary] = Field(default_factory=list)
    report_paths: Dict[str, str] = Field(default_factory=dict)


class ReportResponse(BaseModel):
    """Validated report content or reference restricted to QA Bot runs."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    format: Literal["json", "html", "run"]
    file_path: str
    content: Optional[str] = None
    data: Optional[Dict[str, Any]] = None

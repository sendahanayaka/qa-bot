"""Versioned workflow and template schemas for browser and desktop replay."""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qa_bot.ai.models import TargetSpec
from qa_bot.core.status import EngineType, RunStatus
from qa_bot.desktop.models import DesktopTargetSpec

WORKFLOW_SCHEMA_VERSION = "1.0"
_SAFE_WORKFLOW_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_PARAM_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class WorkflowTargetMode(str, Enum):
    BROWSER = "browser"
    DESKTOP = "desktop"
    HYBRID = "hybrid"


class WorkflowParameter(BaseModel):
    """Parameter definition for reusable workflow templates."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(default="string", description="Parameter type: string, integer, float, boolean")
    required: bool = True
    default: Optional[Any] = None
    description: str = ""
    sensitive: bool = False


class WorkflowStep(BaseModel):
    """Single recorded or templated action step for safe semantic replay."""

    model_config = ConfigDict(extra="forbid")

    step_index: int = Field(..., ge=1)
    engine: EngineType = EngineType.CDP_BROWSER
    action: str
    browser_target: Optional[TargetSpec] = None
    desktop_target: Optional[DesktopTargetSpec] = None
    url: Optional[str] = None
    input_text: Optional[str] = None
    key: Optional[str] = None
    direction: Optional[str] = None
    amount: Optional[int] = None
    wait_seconds: Optional[float] = Field(default=None, ge=0.1, le=30.0)
    expected_outcome: str = ""
    is_consequential: bool = False

    @model_validator(mode="after")
    def _validate_step(self) -> "WorkflowStep":
        allowed = {
            "navigate",
            "click",
            "double_click",
            "type",
            "key",
            "hover",
            "scroll",
            "screenshot",
            "wait",
            "focus_window",
        }
        if self.action not in allowed:
            raise ValueError(f"Unsupported workflow action '{self.action}'.")
        if self.action == "navigate" and not self.url:
            raise ValueError("Workflow 'navigate' step requires 'url'.")
        if self.action == "type" and self.input_text is None:
            raise ValueError("Workflow 'type' step requires 'input_text'.")
        if self.action == "key" and not self.key:
            raise ValueError("Workflow 'key' step requires 'key'.")
        return self


class WorkflowDefinition(BaseModel):
    """Versioned, reusable workflow template persisted as JSON."""

    model_config = ConfigDict(extra="ignore")

    schema_version: str = WORKFLOW_SCHEMA_VERSION
    workflow_id: str
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    version: int = Field(default=1, ge=1)
    target_mode: WorkflowTargetMode = WorkflowTargetMode.BROWSER
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    source_run_id: Optional[str] = None
    parameters: Dict[str, WorkflowParameter] = Field(default_factory=dict)
    steps: List[WorkflowStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_id(self) -> "WorkflowDefinition":
        if not _SAFE_WORKFLOW_ID_RE.match(self.workflow_id):
            raise ValueError(
                f"Invalid workflow_id '{self.workflow_id}'. Use 1-64 alphanumeric, '-' or '_' characters."
            )
        return self


class WorkflowReplayResult(BaseModel):
    """Outcome summary of a replayed workflow execution."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    workflow_id: str
    workflow_version: int
    status: RunStatus
    steps_total: int
    steps_executed: int
    steps_verified: int
    summary: str = ""
    report_paths: Dict[str, str] = Field(default_factory=dict)

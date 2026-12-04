"""Strict schemas for AI-proposed actions, sanitized observations, and guided test results."""

from enum import Enum
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qa_bot.core.status import RunStatus


class AllowedActionType(str, Enum):
    """Strictly allowlisted browser actions the AI agent may propose."""

    CLICK = "click"
    TYPE = "type"
    KEY = "key"
    HOVER = "hover"
    SCROLL = "scroll"
    NAVIGATE = "navigate"
    SCREENSHOT = "screenshot"
    WAIT = "wait"
    FINISH = "finish"


class TargetSpec(BaseModel):
    """Structured element target specification."""

    model_config = ConfigDict(extra="forbid")

    selector: Optional[str] = None
    text: Optional[str] = None
    role: Optional[str] = None
    attributes: Optional[Dict[str, str]] = None

    def has_locator(self) -> bool:
        return bool(self.selector or self.text or self.role or self.attributes)

    def describe(self) -> str:
        parts = []
        if self.selector:
            parts.append(f"selector={self.selector}")
        if self.text:
            parts.append(f"text={self.text}")
        if self.role:
            parts.append(f"role={self.role}")
        return ", ".join(parts) or "element"


class ProposedAction(BaseModel):
    """Strictly validated action proposal returned by an AI provider."""

    model_config = ConfigDict(extra="forbid")

    action: AllowedActionType
    reasoning: str = Field(..., min_length=1, max_length=1000)
    target: Optional[TargetSpec] = None
    url: Optional[str] = None
    input_text: Optional[str] = None
    key: Optional[str] = None
    direction: Optional[str] = None
    amount: Optional[int] = Field(default=None, ge=50, le=3000)
    wait_seconds: Optional[float] = Field(default=None, ge=0.1, le=10.0)
    expected_outcome: Optional[str] = ""
    is_consequential: Optional[bool] = False
    goal_completed: Optional[bool] = None
    completion_summary: Optional[str] = None

    @model_validator(mode="after")
    def _validate_action_fields(self) -> "ProposedAction":
        if self.expected_outcome is None:
            self.expected_outcome = ""
        if self.is_consequential is None:
            self.is_consequential = False

        if self.action in (AllowedActionType.CLICK, AllowedActionType.HOVER):
            if not self.target or not self.target.has_locator():
                raise ValueError(f"Action '{self.action.value}' requires a target with selector, text, role, or attributes.")
        elif self.action == AllowedActionType.TYPE:
            if not self.target or not self.target.has_locator():
                raise ValueError("Action 'type' requires a target element.")
            if self.input_text is None:
                raise ValueError("Action 'type' requires 'input_text'.")
        elif self.action == AllowedActionType.KEY:
            if not self.key or not self.key.strip():
                raise ValueError("Action 'key' requires a non-empty 'key'.")
        elif self.action == AllowedActionType.SCROLL:
            norm_dir = (self.direction or "down").strip().lower()
            allowed_dirs = ("up", "down", "left", "right", "top", "bottom", "into_view")
            if norm_dir not in allowed_dirs:
                raise ValueError(f"Invalid scroll direction '{self.direction}'. Expected one of: {', '.join(allowed_dirs)}.")
            self.direction = norm_dir
            if norm_dir == "into_view" and (not self.target or not self.target.selector):
                raise ValueError("Action 'scroll' with direction='into_view' requires target.selector.")
            if norm_dir in ("up", "down", "left", "right") and self.amount is None:
                self.amount = 400
        elif self.action == AllowedActionType.WAIT:
            if self.wait_seconds is None:
                raise ValueError("Action 'wait' requires 'wait_seconds' between 0.1 and 10.0.")
        elif self.action == AllowedActionType.NAVIGATE:
            if not self.url or not self.url.strip():
                raise ValueError("Action 'navigate' requires a non-empty 'url'.")
            parsed = urlparse(self.url.strip())
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"Action 'navigate' requires a valid http/https URL, got '{self.url}'.")
        return self


class PageObservation(BaseModel):
    """Sanitized, untrusted page observation passed to the AI planner."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str = ""
    ready_state: str = ""
    text_preview: str = ""
    elements: List[Dict[str, Any]] = Field(default_factory=list)
    visited_urls: List[str] = Field(default_factory=list)
    navigation_summary: List[Dict[str, Any]] = Field(default_factory=list)


class GuidedTestResult(BaseModel):
    """Structured outcome of a task-guided testing run."""

    run_id: str
    status: RunStatus
    goal: str
    goal_verified: bool = False
    steps_executed: int = 0
    summary: str = ""
    report_paths: Dict[str, str] = Field(default_factory=dict)

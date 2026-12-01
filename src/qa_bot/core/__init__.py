"""Core models, identifiers, and status definitions for QA Bot."""

from qa_bot.core.models import (
    SCHEMA_VERSION,
    EvidenceReference,
    ExecutionEvent,
    RunMetadata,
    RunRecord,
    RunResult,
    ScreenshotRecord,
    StepRecord,
    StepResult,
)
from qa_bot.core.run_id import generate_run_id, is_valid_run_id
from qa_bot.core.status import (
    EngineType,
    EventType,
    ExecutionMode,
    FailureCategory,
    RunStatus,
    StepStatus,
    VerificationStatus,
)

__all__ = [
    "EngineType",
    "EvidenceReference",
    "EventType",
    "ExecutionMode",
    "ExecutionEvent",
    "FailureCategory",
    "RunMetadata",
    "RunRecord",
    "RunResult",
    "RunStatus",
    "SCHEMA_VERSION",
    "ScreenshotRecord",
    "StepRecord",
    "StepResult",
    "StepStatus",
    "VerificationStatus",
    "generate_run_id",
    "is_valid_run_id",
]

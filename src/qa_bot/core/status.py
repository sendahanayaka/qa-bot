"""Basic status and enumeration values for QA Bot core operations."""

from enum import Enum


class RunStatus(str, Enum):
    """Overall status of an execution run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class StepStatus(str, Enum):
    """Status of an individual step or action within a run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class VerificationStatus(str, Enum):
    """Outcomes of deterministic or visual verification.

    As defined in Section 3.7 of QA Bot specification:
    verified, failed, uncertain, or not verified.
    """

    VERIFIED = "verified"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    NOT_VERIFIED = "not_verified"


class FailureCategory(str, Enum):
    """Classification of execution failures for diagnostics and reporting."""

    TARGET_NOT_FOUND = "target_not_found"
    TARGET_NOT_VISIBLE = "target_not_visible"
    CLICK_INPUT_FAILED = "click_input_failed"
    UNEXPECTED_STATE = "unexpected_state"
    TIMEOUT = "timeout"
    NAVIGATION_ERROR = "navigation_error"
    BROWSER_ENGINE_FAILURE = "browser_engine_failure"
    DESKTOP_ENGINE_FAILURE = "desktop_engine_failure"
    OCR_VISION_UNCERTAINTY = "ocr_vision_uncertainty"
    VERIFICATION_FAILURE = "verification_failure"
    LLM_API_FAILURE = "llm_api_failure"
    SAFETY_POLICY_REFUSAL = "safety_policy_refusal"
    UNKNOWN = "unknown"


class ExecutionMode(str, Enum):
    """Operational mode requested by the user or integration."""

    AUTONOMOUS_SCAN = "autonomous_scan"
    TASK_GUIDED = "task_guided"
    WORKFLOW_REPLAY = "workflow_replay"
    API = "api"


class EngineType(str, Enum):
    """Automation engine responsible for executing an action."""

    CDP_BROWSER = "cdp_browser"
    WINDOWS_DESKTOP = "windows_desktop"
    VISION_FALLBACK = "vision_fallback"
    SYSTEM = "system"
    NONE = "none"


class EventType(str, Enum):
    """Types of execution events emitted during a run."""

    RUN_STARTED = "run_started"
    BROWSER_LAUNCHED = "browser_launched"
    PAGE_NAVIGATION_STARTED = "page_navigation_started"
    PAGE_LOADED = "page_loaded"
    PAGE_DISCOVERED = "page_discovered"
    STEP_STARTED = "step_started"
    ACTION_DISPATCHED = "action_dispatched"
    ACTION_VERIFIED = "action_verified"
    ACTION_FAILED = "action_failed"
    VERIFICATION_UNCERTAIN = "verification_uncertain"
    SCREENSHOT_CAPTURED = "screenshot_captured"
    WARNING_GENERATED = "warning_generated"
    RECOVERY_ATTEMPTED = "recovery_attempted"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_RESOLVED = "approval_resolved"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_INTERRUPTED = "run_interrupted"
    RUN_CANCELLED = "run_cancelled"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    VERIFICATION_PERFORMED = "verification_performed"
    EVIDENCE_CAPTURED = "evidence_captured"
    LOG_EMITTED = "log_emitted"

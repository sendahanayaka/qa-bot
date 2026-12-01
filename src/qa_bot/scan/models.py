"""Typed data models for Autonomous Website Scanning (Phase 5)."""

from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field

from qa_bot.ai.models import ProposedAction
from qa_bot.core.status import RunStatus, VerificationStatus


class CrawlScope(str, Enum):
    """Allowed crawl boundary for Autonomous Scan."""

    SAME_ORIGIN = "same-origin"
    ALLOWLIST = "allowlist"


class ScanStopReason(str, Enum):
    """Explicit reason why the website discovery phase stopped."""

    COMPLETED_DISCOVERY = "completed_discovery"
    MAX_PAGES_REACHED = "max_pages_reached"
    MAX_DEPTH_REACHED = "max_depth_reached"
    TIME_LIMIT_REACHED = "time_limit_reached"
    USER_CANCELLED = "user_cancelled"
    FATAL_ERROR = "fatal_error"


class ScanTestStatus(str, Enum):
    """Lifecycle status of a scan test case, distinct from page discovery."""

    DISCOVERED = "discovered"
    PROPOSED = "proposed"
    REQUIRES_APPROVAL = "requires_approval"
    EXECUTED = "executed"
    VERIFIED = "verified"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    NOT_EXECUTED = "not_executed"


class DiscoveredLink(BaseModel):
    """A link extracted from a discovered page."""

    url: str
    normalized_url: str
    label: str = ""
    is_internal: bool = True
    in_scope: bool = True
    source_page: str
    selector: Optional[str] = None


class CandidateElement(BaseModel):
    """An interactive control or form discovered on a page."""

    page_url: str
    element_type: str  # link, button, search, form, input, select, checkbox, tab, other
    label: str = ""
    accessible_name: Optional[str] = None
    selector: Optional[str] = None
    target_url: Optional[str] = None
    form_method: Optional[str] = None
    form_action: Optional[str] = None
    visible: bool = True
    enabled: bool = True
    safety_classification: str = "safe_read_only"  # safe_read_only | consequential | sensitive


class DiscoveredPage(BaseModel):
    """Metadata and candidate structures extracted from a scanned page."""

    url: str
    normalized_url: str
    canonical_url: Optional[str] = None
    title: str = ""
    depth: int = 0
    headings: List[str] = Field(default_factory=list)
    links: List[DiscoveredLink] = Field(default_factory=list)
    candidate_elements: List[CandidateElement] = Field(default_factory=list)
    screenshot_path: Optional[str] = None
    error: Optional[str] = None
    visited: bool = False


class GeneratedTestCase(BaseModel):
    """Strict schema for a candidate or AI-generated test case."""

    model_config = ConfigDict(extra="forbid")

    test_id: str = Field(default_factory=lambda: f"test_{uuid.uuid4().hex[:8]}")
    title: str = Field(..., min_length=1, max_length=200)
    source_page_url: str
    category: str = "navigation"
    preconditions: List[str] = Field(default_factory=list)
    steps: List[ProposedAction] = Field(..., min_length=1, max_length=6)
    expected_outcome: str = ""
    safety_classification: str = "safe"  # safe | requires_approval
    requires_approval: bool = False
    source: str = "deterministic"  # deterministic | ai


class ScanTestResult(BaseModel):
    """Outcome of a single scan test case."""

    test_id: str
    title: str
    source_page_url: str
    source: str = "deterministic"
    safety_classification: str = "safe"
    requires_approval: bool = False
    status: ScanTestStatus = ScanTestStatus.NOT_EXECUTED
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    evidence: str = ""
    screenshot_paths: List[str] = Field(default_factory=list)
    error_message: Optional[str] = None


class ScanSummary(BaseModel):
    """Complete summary of an Autonomous Scan run."""

    run_id: str
    status: RunStatus
    start_url: str
    scope: str
    limits: Dict[str, Any] = Field(default_factory=dict)
    reached: Dict[str, Any] = Field(default_factory=dict)
    stop_reason: ScanStopReason = ScanStopReason.COMPLETED_DISCOVERY
    ai_available: bool = False
    ai_status_message: str = ""
    discovered_pages: List[DiscoveredPage] = Field(default_factory=list)
    out_of_scope_links: List[DiscoveredLink] = Field(default_factory=list)
    generated_tests: List[GeneratedTestCase] = Field(default_factory=list)
    test_results: List[ScanTestResult] = Field(default_factory=list)
    report_paths: Dict[str, str] = Field(default_factory=dict)

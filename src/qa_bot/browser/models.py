"""Structured data models for browser targets, DOM elements, screenshots, and verified actions."""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from qa_bot.core.models import EvidenceReference
from qa_bot.core.status import FailureCategory, VerificationStatus


class BrowserTarget(BaseModel):
    """Represents a discoverable CDP browser target (tab, page, iframe, etc.)."""

    target_id: str
    target_type: str
    title: str = ""
    url: str = ""
    ws_url: Optional[str] = None


class BoundingBox(BaseModel):
    """Screen/viewport coordinates of a DOM element."""

    x: float
    y: float
    width: float
    height: float

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2.0


class ElementInfo(BaseModel):
    """Detailed inspection data for a DOM element."""

    tag: str
    text: str = ""
    attributes: Dict[str, str] = Field(default_factory=dict)
    role: Optional[str] = None
    visible: bool = False
    enabled: bool = True
    editable: bool = False
    bounding_box: Optional[BoundingBox] = None
    selector: Optional[str] = None
    value: Optional[str] = None
    frame_id: Optional[str] = None
    accessible_name: str = ""
    is_navigation: bool = False
    nav_destination: Optional[str] = None


class NavigationItem(BaseModel):
    """Dynamically discovered navigation item with semantic metadata."""

    label: str
    role: Optional[str] = None
    tag: str
    selector: Optional[str] = None
    destination: Optional[str] = None
    in_nav_container: bool = False
    is_external: bool = False
    visible: bool = True
    enabled: bool = True


class FrameInfo(BaseModel):
    """Metadata for a browser frame or iframe in the CDP frame tree."""

    frame_id: str
    parent_frame_id: Optional[str] = None
    name: str = ""
    url: str = ""
    security_origin: Optional[str] = None
    is_main_frame: bool = False
    is_cross_origin: bool = False
    accessible: bool = True


class DownloadRecord(BaseModel):
    """Metadata for a monitored browser file download."""

    guid: str
    url: str = ""
    suggested_filename: str = ""
    final_filename: Optional[str] = None
    file_path: Optional[str] = None
    status: str = "in_progress"  # in_progress, completed, canceled, failed
    total_bytes: int = 0
    received_bytes: int = 0
    error_message: Optional[str] = None


class DOMSnapshot(BaseModel):
    """Structured snapshot of the current page state and interactive elements."""

    url: str
    title: str = ""
    ready_state: str = ""
    text_preview: str = ""
    elements: List[ElementInfo] = Field(default_factory=list)


class ScreenshotResult(BaseModel):
    """Result of a local screenshot capture operation."""

    file_path: str
    full_page: bool = False
    run_id: str
    step_id: Optional[str] = None
    byte_size: int = 0


class ActionResult(BaseModel):
    """Structured outcome of a browser action with explicit verification status."""

    action: str
    dispatched: bool = False
    executed: bool = False
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_notes: str = ""
    before_url: Optional[str] = None
    after_url: Optional[str] = None
    element: Optional[ElementInfo] = None
    evidence: List[EvidenceReference] = Field(default_factory=list)
    error_message: Optional[str] = None
    failure_category: Optional[FailureCategory] = None
    data: Dict[str, Any] = Field(default_factory=dict)

    @property
    def is_verified(self) -> bool:
        return self.verification_status == VerificationStatus.VERIFIED

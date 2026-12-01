"""Structured models for Windows desktop inspection, actions, OCR, and hybrid routing."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field

from qa_bot.browser.models import EvidenceReference
from qa_bot.core.status import EngineType, FailureCategory, VerificationStatus


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DesktopBoundingBox(BaseModel):
    """Screen-space bounding box in pixels."""

    model_config = ConfigDict(extra="ignore")

    x: int
    y: int
    width: int
    height: int

    @property
    def center_x(self) -> int:
        return self.x + (self.width // 2)

    @property
    def center_y(self) -> int:
        return self.y + (self.height // 2)

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < (self.x + self.width) and self.y <= py < (self.y + self.height)


class WindowInfo(BaseModel):
    """Metadata describing a top-level Windows application window."""

    model_config = ConfigDict(extra="ignore")

    handle: int
    title: str = ""
    process_id: Optional[int] = None
    process_name: Optional[str] = None
    class_name: Optional[str] = None
    control_type: Optional[str] = None
    visible: bool = True
    enabled: bool = True
    minimized: bool = False
    bounding_box: Optional[DesktopBoundingBox] = None


class DesktopControl(BaseModel):
    """Inspected UI Automation control node with semantic properties."""

    model_config = ConfigDict(extra="ignore")

    control_type: str = "Unknown"
    name: str = ""
    automation_id: Optional[str] = None
    class_name: Optional[str] = None
    role: Optional[str] = None
    value: Optional[str] = None
    handle: Optional[int] = None
    visible: bool = True
    enabled: bool = True
    focusable: bool = False
    has_keyboard_focus: bool = False
    depth: int = 0
    bounding_box: Optional[DesktopBoundingBox] = None
    properties: Dict[str, Any] = Field(default_factory=dict)

    def matches(
        self,
        *,
        name: Optional[str] = None,
        automation_id: Optional[str] = None,
        control_type: Optional[str] = None,
        role: Optional[str] = None,
    ) -> bool:
        if automation_id and (self.automation_id or "").strip() != automation_id.strip():
            return False
        if control_type and self.control_type.strip().lower() != control_type.strip().lower():
            return False
        if role and (self.role or self.control_type).strip().lower() != role.strip().lower():
            return False
        if name:
            needle = name.strip().lower()
            haystack = self.name.strip().lower()
            if needle != haystack and needle not in haystack:
                return False
        return True


class DesktopSnapshot(BaseModel):
    """Structured read-only snapshot of an inspected desktop window and its controls."""

    model_config = ConfigDict(extra="ignore")

    window: WindowInfo
    controls: List[DesktopControl] = Field(default_factory=list)
    captured_at: datetime = Field(default_factory=_utc_now)


class DesktopTargetSpec(BaseModel):
    """Semantic, visual/OCR, or guarded coordinate target specification."""

    model_config = ConfigDict(extra="forbid")

    window_title: Optional[str] = None
    window_handle: Optional[int] = None
    automation_id: Optional[str] = None
    name: Optional[str] = None
    control_type: Optional[str] = None
    role: Optional[str] = None
    ocr_text: Optional[str] = None
    x: Optional[int] = None
    y: Optional[int] = None

    def has_semantic_locator(self) -> bool:
        return bool(self.automation_id or self.name or self.control_type or self.role)

    def has_ocr_locator(self) -> bool:
        return bool(self.ocr_text and self.ocr_text.strip())

    def has_coordinate_locator(self) -> bool:
        return self.x is not None and self.y is not None

    def describe(self) -> str:
        parts: List[str] = []
        if self.automation_id:
            parts.append(f"automation_id={self.automation_id}")
        if self.name:
            parts.append(f"name={self.name}")
        if self.control_type:
            parts.append(f"control_type={self.control_type}")
        if self.role:
            parts.append(f"role={self.role}")
        if self.ocr_text:
            parts.append(f"ocr_text={self.ocr_text}")
        if self.has_coordinate_locator():
            parts.append(f"coords=({self.x}, {self.y})")
        return ", ".join(parts) or "desktop_target"


class DesktopActionResult(BaseModel):
    """Outcome of a desktop or hybrid action with engine & verification metadata."""

    model_config = ConfigDict(extra="ignore")

    action: str
    engine: EngineType = EngineType.WINDOWS_DESKTOP
    target_method: str = "semantic_uia"
    routing_reason: Optional[str] = None
    dispatched: bool = False
    executed: bool = False
    window_title: Optional[str] = None
    window_handle: Optional[int] = None
    control: Optional[DesktopControl] = None
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_notes: str = ""
    evidence: List[EvidenceReference] = Field(default_factory=list)
    error_message: Optional[str] = None
    failure_category: Optional[FailureCategory] = None
    data: Dict[str, Any] = Field(default_factory=dict)


class OCRMatch(BaseModel):
    """Single OCR-detected text region with bounding box and confidence."""

    model_config = ConfigDict(extra="ignore")

    text: str
    confidence: float = Field(..., ge=0.0, le=100.0)
    bounding_box: DesktopBoundingBox


class OCRResult(BaseModel):
    """Structured result from OCR inspection on a screenshot."""

    model_config = ConfigDict(extra="ignore")

    engine_name: str = "tesseract"
    screenshot_path: str
    image_width: int
    image_height: int
    full_text: str = ""
    matches: List[OCRMatch] = Field(default_factory=list)


class ScreenScreenshotContext(BaseModel):
    """Fresh screenshot metadata used to validate coordinate-based fallback."""

    model_config = ConfigDict(extra="ignore")

    file_path: str
    captured_at_monotonic: float
    screen_width: int
    screen_height: int
    origin_x: int = 0
    origin_y: int = 0
    window_handle: Optional[int] = None
    window_title: Optional[str] = None


class EngineCapabilities(BaseModel):
    """Explicit capability advertisement for an automation engine."""

    model_config = ConfigDict(extra="ignore")

    engine: EngineType
    available: bool = True
    supports_semantic_dom: bool = False
    supports_semantic_uia: bool = False
    supports_ocr_vision: bool = False
    supports_coordinates: bool = False
    reason: Optional[str] = None


class RoutingDecision(BaseModel):
    """Explicit, auditable decision made by HybridEngineRouter."""

    model_config = ConfigDict(extra="ignore")

    selected_engine: EngineType
    target_method: str
    reason: str
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    requires_approval: bool = False
    allowed: bool = True
    refusal_reason: Optional[str] = None

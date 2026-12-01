"""Hybrid Engine Router for selecting CDP Browser, Windows UIA, OCR, or guarded coordinates."""

import time
from typing import Optional

from qa_bot.ai.models import TargetSpec
from qa_bot.browser.engine import BrowserEngine
from qa_bot.config.settings import DesktopConfig
from qa_bot.core.status import EngineType, EventType, FailureCategory, VerificationStatus
from qa_bot.desktop.coordinates import GuardedCoordinateExecutor
from qa_bot.desktop.engine import DesktopEngineInterface
from qa_bot.desktop.exceptions import CoordinateSafetyError, OCRError
from qa_bot.desktop.models import (
    DesktopActionResult,
    DesktopTargetSpec,
    EngineCapabilities,
    RoutingDecision,
    ScreenScreenshotContext,
)
from qa_bot.desktop.ocr import OCRProvider
from qa_bot.desktop.platform import get_screen_bounds
from qa_bot.reporting.service import RunReporter


class HybridEngineRouter:
    """Selects the safest, highest-evidence automation engine for each action."""

    def __init__(
        self,
        *,
        browser_engine: Optional[BrowserEngine] = None,
        desktop_engine: Optional[DesktopEngineInterface] = None,
        ocr_provider: Optional[OCRProvider] = None,
        coordinate_executor: Optional[GuardedCoordinateExecutor] = None,
        desktop_config: Optional[DesktopConfig] = None,
        reporter: Optional[RunReporter] = None,
    ) -> None:
        self.browser_engine = browser_engine
        self.desktop_engine = desktop_engine
        self.ocr_provider = ocr_provider
        self.desktop_config = desktop_config or DesktopConfig()
        self.coordinate_executor = coordinate_executor or GuardedCoordinateExecutor(
            max_screenshot_age_seconds=self.desktop_config.screenshot_stale_seconds
        )
        self.reporter = reporter

    def get_capabilities(self) -> dict[EngineType, EngineCapabilities]:
        browser_ok = bool(self.browser_engine and self.browser_engine.is_connected)
        desktop_ok = self.desktop_engine is not None
        ocr_ok = bool(
            self.desktop_config.ocr_enabled
            and self.ocr_provider is not None
            and self.ocr_provider.is_available()
        )
        coords_ok = bool(desktop_ok and self.desktop_config.coordinate_fallback_enabled)
        return {
            EngineType.CDP_BROWSER: EngineCapabilities(
                engine=EngineType.CDP_BROWSER,
                available=browser_ok,
                supports_semantic_dom=browser_ok,
                reason=None if browser_ok else "No active CDP browser session.",
            ),
            EngineType.WINDOWS_DESKTOP: EngineCapabilities(
                engine=EngineType.WINDOWS_DESKTOP,
                available=desktop_ok,
                supports_semantic_uia=desktop_ok,
                reason=None if desktop_ok else "Desktop UI Automation engine not configured.",
            ),
            EngineType.VISION_FALLBACK: EngineCapabilities(
                engine=EngineType.VISION_FALLBACK,
                available=ocr_ok or coords_ok,
                supports_ocr_vision=ocr_ok,
                supports_coordinates=coords_ok,
                reason=None if (ocr_ok or coords_ok) else "OCR and coordinate fallback disabled or unavailable.",
            ),
        }

    def _record_routing_event(self, action: str, decision: RoutingDecision) -> None:
        if not self.reporter:
            return
        self.reporter.emit_event(
            EventType.LOG_EMITTED,
            f"Router selected {decision.selected_engine.value} ({decision.target_method}): {decision.reason}",
            payload={
                "action": action,
                "selected_engine": decision.selected_engine.value,
                "target_method": decision.target_method,
                "routing_reason": decision.reason,
                "confidence": decision.confidence,
                "allowed": decision.allowed,
            },
            terminal_tag="ROUTER",
        )

    def decide_route(
        self,
        *,
        action: str,
        context_mode: str = "auto",
        browser_target: Optional[TargetSpec] = None,
        desktop_target: Optional[DesktopTargetSpec] = None,
        is_consequential: bool = False,
        target_ambiguous: bool = False,
    ) -> RoutingDecision:
        """Select the appropriate engine based on target type, context, evidence, and safety."""
        caps = self.get_capabilities()

        if target_ambiguous:
            decision = RoutingDecision(
                selected_engine=EngineType.NONE,
                target_method="none",
                reason="Target identification is ambiguous; refusing to guess or fall back to coordinates.",
                confidence=0.0,
                requires_approval=is_consequential,
                allowed=False,
                refusal_reason="Ambiguous target cannot be safely interacted with.",
            )
            self._record_routing_event(action, decision)
            return decision

        # 1. Browser CDP priority when browser context is requested or active with a browser target
        if context_mode in ("browser", "auto"):
            has_browser_loc = browser_target is not None and browser_target.has_locator()
            if context_mode == "browser" or (has_browser_loc and caps[EngineType.CDP_BROWSER].available):
                if caps[EngineType.CDP_BROWSER].available:
                    decision = RoutingDecision(
                        selected_engine=EngineType.CDP_BROWSER,
                        target_method="semantic_dom",
                        reason="Active CDP browser session available for web DOM interaction.",
                        confidence=1.0,
                        requires_approval=is_consequential,
                    )
                    self._record_routing_event(action, decision)
                    return decision
                if context_mode == "browser":
                    decision = RoutingDecision(
                        selected_engine=EngineType.NONE,
                        target_method="none",
                        reason="Browser context requested, but no active CDP browser connection exists.",
                        confidence=0.0,
                        allowed=False,
                        refusal_reason="Browser CDP engine unavailable.",
                    )
                    self._record_routing_event(action, decision)
                    return decision

        # 2. Windows UI Automation priority for native desktop semantic targets
        if desktop_target and desktop_target.has_semantic_locator():
            if not caps[EngineType.WINDOWS_DESKTOP].available:
                decision = RoutingDecision(
                    selected_engine=EngineType.NONE,
                    target_method="semantic_uia",
                    reason="Semantic desktop target provided, but Windows UI Automation engine is unavailable.",
                    confidence=0.0,
                    allowed=False,
                    refusal_reason="Windows UI Automation engine unavailable.",
                )
                self._record_routing_event(action, decision)
                return decision

            decision = RoutingDecision(
                selected_engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                reason="Semantic UI Automation locator available (automation_id/name/control_type/role); coordinates not used.",
                confidence=1.0,
                requires_approval=is_consequential,
            )
            self._record_routing_event(action, decision)
            return decision

        # Window-level actions without element locator (e.g. screenshot, key, scroll, focus_window)
        if action in ("screenshot", "key", "scroll", "focus_window", "wait") and caps[EngineType.WINDOWS_DESKTOP].available:
            decision = RoutingDecision(
                selected_engine=EngineType.WINDOWS_DESKTOP,
                target_method="window_context",
                reason=f"Window-level desktop action '{action}' routed to Windows UI Automation engine.",
                confidence=1.0,
                requires_approval=is_consequential,
            )
            self._record_routing_event(action, decision)
            return decision

        # 3. OCR / visual assistance ONLY when semantic targeting is unavailable
        if desktop_target and desktop_target.has_ocr_locator():
            if is_consequential:
                decision = RoutingDecision(
                    selected_engine=EngineType.NONE,
                    target_method="ocr_vision",
                    reason="OCR/visual recognition cannot independently authorize consequential actions.",
                    confidence=0.0,
                    requires_approval=True,
                    allowed=False,
                    refusal_reason="Consequential action requires semantic verification and explicit approval, not OCR alone.",
                )
                self._record_routing_event(action, decision)
                return decision

            if not caps[EngineType.VISION_FALLBACK].supports_ocr_vision:
                reason = (
                    self.ocr_provider.unavailable_reason()
                    if self.ocr_provider
                    else "OCR provider is not configured."
                )
                decision = RoutingDecision(
                    selected_engine=EngineType.NONE,
                    target_method="ocr_vision",
                    reason=f"OCR requested because semantic target unavailable, but OCR is unavailable: {reason}",
                    confidence=0.0,
                    allowed=False,
                    refusal_reason=reason,
                )
                self._record_routing_event(action, decision)
                return decision

            decision = RoutingDecision(
                selected_engine=EngineType.VISION_FALLBACK,
                target_method="ocr_vision",
                reason="Semantic UIA locator unavailable; using OCR visual assistance.",
                confidence=0.75,
                requires_approval=is_consequential,
            )
            self._record_routing_event(action, decision)
            return decision

        # 4. Guarded coordinate fallback ONLY when semantic and OCR targeting are unavailable
        if desktop_target and desktop_target.has_coordinate_locator():
            if not self.desktop_config.coordinate_fallback_enabled:
                decision = RoutingDecision(
                    selected_engine=EngineType.NONE,
                    target_method="coordinate_fallback",
                    reason="Coordinate fallback is disabled by configuration.",
                    confidence=0.0,
                    allowed=False,
                    refusal_reason="Coordinate fallback disabled.",
                )
                self._record_routing_event(action, decision)
                return decision

            if is_consequential:
                decision = RoutingDecision(
                    selected_engine=EngineType.NONE,
                    target_method="coordinate_fallback",
                    reason="Coordinate fallback cannot independently authorize consequential actions.",
                    confidence=0.0,
                    requires_approval=True,
                    allowed=False,
                    refusal_reason="Consequential action refused for unverified coordinate fallback.",
                )
                self._record_routing_event(action, decision)
                return decision

            decision = RoutingDecision(
                selected_engine=EngineType.VISION_FALLBACK,
                target_method="coordinate_fallback",
                reason="Semantic UIA and OCR targeting unavailable; using guarded coordinate fallback.",
                confidence=0.5,
                requires_approval=is_consequential,
            )
            self._record_routing_event(action, decision)
            return decision

        decision = RoutingDecision(
            selected_engine=EngineType.NONE,
            target_method="none",
            reason="No valid semantic, OCR, or guarded coordinate target provided.",
            confidence=0.0,
            allowed=False,
            refusal_reason="Insufficient target identification evidence.",
        )
        self._record_routing_event(action, decision)
        return decision

    def execute_desktop_action(
        self,
        *,
        action: str,
        target: Optional[DesktopTargetSpec] = None,
        input_text: Optional[str] = None,
        key: Optional[str] = None,
        direction: str = "down",
        amount: int = 3,
        double_click: bool = False,
        is_consequential: bool = False,
        screenshot_ctx: Optional[ScreenScreenshotContext] = None,
    ) -> DesktopActionResult:
        """Route and execute a desktop action through UIA, OCR, or guarded coordinates."""
        decision = self.decide_route(
            action=action,
            context_mode="desktop",
            desktop_target=target,
            is_consequential=is_consequential,
        )
        if not decision.allowed or decision.selected_engine == EngineType.NONE:
            return DesktopActionResult(
                action=action,
                engine=EngineType.NONE,
                target_method=decision.target_method,
                routing_reason=decision.reason,
                dispatched=False,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes=decision.reason,
                error_message=decision.refusal_reason or decision.reason,
                failure_category=FailureCategory.SAFETY_POLICY_REFUSAL,
            )

        if decision.selected_engine == EngineType.WINDOWS_DESKTOP:
            assert self.desktop_engine is not None
            if action == "click" and target:
                res = self.desktop_engine.click(target, double_click=double_click)
            elif action == "double_click" and target:
                res = self.desktop_engine.click(target, double_click=True)
            elif action == "type" and target:
                res = self.desktop_engine.type_text(input_text or "", target)
            elif action == "key":
                res = self.desktop_engine.press_key(key or "")
            elif action == "scroll":
                res = self.desktop_engine.scroll(direction=direction, amount=amount, target=target)
            elif action == "focus_window" and target:
                res = self.desktop_engine.focus_window(title=target.window_title, handle=target.window_handle)
            elif action == "screenshot":
                res = self.desktop_engine.capture_screenshot(
                    label="desktop",
                    window_handle=target.window_handle if target else None,
                    full_screen=not bool(target and target.window_handle),
                )
            else:
                res = DesktopActionResult(
                    action=action,
                    engine=EngineType.WINDOWS_DESKTOP,
                    target_method=decision.target_method,
                    routing_reason=decision.reason,
                    verification_status=VerificationStatus.FAILED,
                    verification_notes=f"Unsupported desktop action '{action}'.",
                    error_message=f"Unsupported desktop action '{action}'.",
                    failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
                )
            res.routing_reason = decision.reason
            return res

        # VISION_FALLBACK: OCR or Guarded Coordinate Fallback
        if decision.target_method == "ocr_vision" and target and target.ocr_text:
            assert self.desktop_engine is not None and self.ocr_provider is not None
            shot_res = self.desktop_engine.capture_screenshot(label="ocr_lookup", full_screen=True)
            if not shot_res.executed or not shot_res.data.get("file_path"):
                return DesktopActionResult(
                    action=action,
                    engine=EngineType.VISION_FALLBACK,
                    target_method="ocr_vision",
                    routing_reason=decision.reason,
                    verification_status=VerificationStatus.FAILED,
                    verification_notes="Failed to capture screenshot for OCR target matching.",
                    error_message=shot_res.error_message,
                    failure_category=FailureCategory.OCR_VISION_UNCERTAINTY,
                )
            try:
                matches = self.ocr_provider.find_text_targets(
                    shot_res.data["file_path"],
                    target.ocr_text,
                    min_confidence=self.desktop_config.ocr_min_confidence,
                )
            except OCRError as exc:
                return DesktopActionResult(
                    action=action,
                    engine=EngineType.VISION_FALLBACK,
                    target_method="ocr_vision",
                    routing_reason=decision.reason,
                    verification_status=VerificationStatus.FAILED,
                    verification_notes="OCR inspection failed.",
                    error_message=str(exc),
                    failure_category=FailureCategory.OCR_VISION_UNCERTAINTY,
                )
            if len(matches) != 1:
                return DesktopActionResult(
                    action=action,
                    engine=EngineType.VISION_FALLBACK,
                    target_method="ocr_vision",
                    routing_reason=decision.reason,
                    verification_status=VerificationStatus.FAILED,
                    verification_notes=(
                        f"OCR target '{target.ocr_text}' was {'not found' if not matches else f'ambiguous ({len(matches)} matches)'}."
                    ),
                    error_message="Refusing OCR action due to missing or ambiguous match.",
                    failure_category=FailureCategory.OCR_VISION_UNCERTAINTY,
                )
            match = matches[0]
            bounds = get_screen_bounds()
            fresh_ctx = ScreenScreenshotContext(
                file_path=shot_res.data["file_path"],
                captured_at_monotonic=time.monotonic(),
                screen_width=bounds.width,
                screen_height=bounds.height,
                origin_x=bounds.x,
                origin_y=bounds.y,
            )
            cx = bounds.x + match.bounding_box.center_x
            cy = bounds.y + match.bounding_box.center_y
            return self.coordinate_executor.click_at(
                cx,
                cy,
                fresh_ctx,
                double_click=double_click,
                target_method="ocr_vision",
                routing_reason=f"{decision.reason} (OCR '{match.text}' conf={match.confidence:.1f}%)",
            )

        if decision.target_method == "coordinate_fallback" and target and target.has_coordinate_locator():
            assert target.x is not None and target.y is not None
            ctx = screenshot_ctx
            if ctx is None and self.desktop_engine is not None:
                shot_res = self.desktop_engine.capture_screenshot(label="coord_guard", full_screen=True)
                if shot_res.executed and shot_res.data.get("file_path"):
                    bounds = get_screen_bounds()
                    ctx = ScreenScreenshotContext(
                        file_path=shot_res.data["file_path"],
                        captured_at_monotonic=time.monotonic(),
                        screen_width=bounds.width,
                        screen_height=bounds.height,
                        origin_x=bounds.x,
                        origin_y=bounds.y,
                    )
            try:
                return self.coordinate_executor.click_at(
                    target.x,
                    target.y,
                    ctx,
                    double_click=double_click,
                    target_method="coordinate_fallback",
                    routing_reason=decision.reason,
                )
            except CoordinateSafetyError as exc:
                return DesktopActionResult(
                    action=action,
                    engine=EngineType.VISION_FALLBACK,
                    target_method="coordinate_fallback",
                    routing_reason=decision.reason,
                    verification_status=VerificationStatus.FAILED,
                    verification_notes="Coordinate safety validation failed.",
                    error_message=str(exc),
                    failure_category=FailureCategory.SAFETY_POLICY_REFUSAL,
                )

        return DesktopActionResult(
            action=action,
            engine=EngineType.NONE,
            target_method=decision.target_method,
            routing_reason=decision.reason,
            verification_status=VerificationStatus.FAILED,
            verification_notes="No executable route matched.",
            failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
        )

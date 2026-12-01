"""Guarded coordinate-based fallback with fresh-screenshot and screen-bounds validation."""

import ctypes
from pathlib import Path
import time
from typing import Callable, Optional

from qa_bot.core.status import EngineType, FailureCategory, VerificationStatus
from qa_bot.desktop.exceptions import CoordinateSafetyError
from qa_bot.desktop.models import (
    DesktopActionResult,
    DesktopBoundingBox,
    ScreenScreenshotContext,
)
from qa_bot.desktop.platform import check_windows_support, get_screen_bounds


class GuardedCoordinateExecutor:
    """Executes coordinate input ONLY after validating freshness, bounds, and screen consistency."""

    def __init__(
        self,
        max_screenshot_age_seconds: float = 5.0,
        bounds_provider: Optional[Callable[[], DesktopBoundingBox]] = None,
        foreground_handle_provider: Optional[Callable[[], int]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.max_screenshot_age_seconds = max(0.5, float(max_screenshot_age_seconds))
        self._bounds_provider = bounds_provider or get_screen_bounds
        self._fg_provider = foreground_handle_provider or self._default_foreground_handle
        self._clock = clock or time.monotonic

    @staticmethod
    def _default_foreground_handle() -> int:
        try:
            return int(ctypes.windll.user32.GetForegroundWindow())  # type: ignore[attr-defined]
        except Exception:
            return 0

    def validate_coordinate_target(
        self,
        x: int,
        y: int,
        screenshot_ctx: Optional[ScreenScreenshotContext],
    ) -> DesktopBoundingBox:
        """Validate screenshot freshness, screen-bounds match, and coordinate containment."""
        if screenshot_ctx is None:
            raise CoordinateSafetyError(
                "Coordinate fallback rejected: a fresh screenshot context is required before coordinate input."
            )

        shot_path = Path(screenshot_ctx.file_path)
        if not shot_path.is_file():
            raise CoordinateSafetyError(
                f"Coordinate fallback rejected: screenshot file '{shot_path}' does not exist."
            )

        age = self._clock() - screenshot_ctx.captured_at_monotonic
        if age < 0 or age > self.max_screenshot_age_seconds:
            raise CoordinateSafetyError(
                f"Coordinate fallback rejected: screenshot is stale ({age:.2f}s old, max {self.max_screenshot_age_seconds:.2f}s)."
            )

        bounds = self._bounds_provider()
        if (
            screenshot_ctx.screen_width != bounds.width
            or screenshot_ctx.screen_height != bounds.height
        ):
            raise CoordinateSafetyError(
                "Coordinate fallback rejected: screen dimensions changed since screenshot "
                f"(screenshot={screenshot_ctx.screen_width}x{screenshot_ctx.screen_height}, "
                f"current={bounds.width}x{bounds.height})."
            )

        if not bounds.contains(x, y):
            raise CoordinateSafetyError(
                f"Coordinate fallback rejected: ({x}, {y}) is outside current screen bounds "
                f"({bounds.x}, {bounds.y}, {bounds.width}x{bounds.height})."
            )

        if screenshot_ctx.window_handle is not None:
            fg = self._fg_provider()
            if fg and fg != screenshot_ctx.window_handle:
                raise CoordinateSafetyError(
                    f"Coordinate fallback rejected: foreground window changed (expected handle={screenshot_ctx.window_handle}, current={fg})."
                )

        return bounds

    def click_at(
        self,
        x: int,
        y: int,
        screenshot_ctx: Optional[ScreenScreenshotContext],
        *,
        double_click: bool = False,
        target_method: str = "coordinate_fallback",
        routing_reason: Optional[str] = None,
    ) -> DesktopActionResult:
        """Click at (x, y) only if all coordinate safety checks pass."""
        action_name = "double_click" if double_click else "click"
        try:
            self.validate_coordinate_target(x, y, screenshot_ctx)
            check_windows_support(require_pywinauto=True)
            from pywinauto import mouse

            if double_click:
                mouse.double_click(coords=(int(x), int(y)))
            else:
                mouse.click(coords=(int(x), int(y)))

            return DesktopActionResult(
                action=action_name,
                engine=EngineType.VISION_FALLBACK,
                target_method=target_method,
                routing_reason=routing_reason,
                dispatched=True,
                executed=True,
                window_title=screenshot_ctx.window_title if screenshot_ctx else None,
                window_handle=screenshot_ctx.window_handle if screenshot_ctx else None,
                # Coordinate/OCR input alone is UNCERTAIN until state change is observed
                verification_status=VerificationStatus.UNCERTAIN,
                verification_notes=(
                    f"Guarded coordinate {action_name} dispatched at ({x}, {y}); "
                    "outcome requires post-action state verification."
                ),
            )
        except CoordinateSafetyError as exc:
            return DesktopActionResult(
                action=action_name,
                engine=EngineType.VISION_FALLBACK,
                target_method=target_method,
                routing_reason=routing_reason,
                dispatched=False,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Coordinate safety check rejected action.",
                error_message=str(exc),
                failure_category=FailureCategory.SAFETY_POLICY_REFUSAL,
            )
        except Exception as exc:
            return DesktopActionResult(
                action=action_name,
                engine=EngineType.VISION_FALLBACK,
                target_method=target_method,
                routing_reason=routing_reason,
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Coordinate fallback execution failed.",
                error_message=str(exc),
                failure_category=FailureCategory.OCR_VISION_UNCERTAINTY,
            )

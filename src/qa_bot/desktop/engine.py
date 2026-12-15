"""Windows UI Automation engine behind a clean, library-agnostic interface."""

from abc import ABC, abstractmethod
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from qa_bot.browser.models import EvidenceReference
from qa_bot.config.settings import DesktopConfig
from qa_bot.core.models import StepRecord, generate_run_id
from qa_bot.core.status import (
    EngineType,
    EventType,
    FailureCategory,
    StepStatus,
    VerificationStatus,
)
from qa_bot.desktop.exceptions import (
    ControlNotFoundError,
    DesktopDependencyError,
    DesktopError,
    WindowNotFoundError,
)
from qa_bot.desktop.models import (
    DesktopActionResult,
    DesktopBoundingBox,
    DesktopControl,
    DesktopSnapshot,
    DesktopTargetSpec,
    WindowInfo,
)
from qa_bot.desktop.platform import capture_pil_screenshot, check_windows_support
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import redact_typed_input, sanitize_text
from qa_bot.reporting.service import RunReporter


def _rect_to_bbox(rect: Any) -> Optional[DesktopBoundingBox]:
    if rect is None:
        return None
    try:
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
        w = max(0, right - left)
        h = max(0, bottom - top)
        if w == 0 and h == 0:
            return None
        return DesktopBoundingBox(x=left, y=top, width=w, height=h)
    except Exception:
        return None


def _get_process_name(pid: Optional[int]) -> Optional[str]:
    if not pid or pid <= 0:
        return None
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        process_query_limited_information = 0x1000
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None
    return None


def _normalize_pywinauto_keys(key_combo: str) -> str:
    """Translate human-friendly key names (e.g. 'Ctrl+S', 'Enter', 'Escape') to pywinauto send_keys syntax."""
    raw = (key_combo or "").strip()
    if not raw:
        return ""
    special_map = {
        "enter": "{ENTER}",
        "return": "{ENTER}",
        "tab": "{TAB}",
        "escape": "{ESC}",
        "esc": "{ESC}",
        "backspace": "{BACKSPACE}",
        "delete": "{DELETE}",
        "del": "{DELETE}",
        "space": "{SPACE}",
        "up": "{UP}",
        "down": "{DOWN}",
        "left": "{LEFT}",
        "right": "{RIGHT}",
        "home": "{HOME}",
        "end": "{END}",
        "pageup": "{PGUP}",
        "pagedown": "{PGDN}",
        "f1": "{F1}",
        "f2": "{F2}",
        "f3": "{F3}",
        "f4": "{F4}",
        "f5": "{F5}",
        "f6": "{F6}",
        "f7": "{F7}",
        "f8": "{F8}",
        "f9": "{F9}",
        "f10": "{F10}",
        "f11": "{F11}",
        "f12": "{F12}",
    }
    if "+" in raw and not raw.startswith("{"):
        parts = [p.strip() for p in raw.split("+") if p.strip()]
        mods = ""
        key_part = ""
        for p in parts:
            pl = p.lower()
            if pl in ("ctrl", "control"):
                mods += "^"
            elif pl == "alt":
                mods += "%"
            elif pl == "shift":
                mods += "+"
            else:
                key_part = special_map.get(pl, p.lower() if len(p) == 1 else f"{{{p.upper()}}}")
        return f"{mods}{key_part}"
    return special_map.get(raw.lower(), raw)


def _normalize_text_for_compare(value: str) -> str:
    """Normalize UIA TextPattern trailing carriage returns while preserving exact content."""
    return value.replace("\r\n", "\n").rstrip("\r\n")


def _read_control_text(ctrl: Any, ctrl_type: str) -> Optional[str]:
    """Read actual text from a UIA control via ValuePattern, TextPattern, or window_text."""
    try:
        if hasattr(ctrl, "get_value"):
            raw_val = ctrl.get_value()
            if raw_val is not None:
                return sanitize_text(str(raw_val))[:2000]
    except Exception:
        pass
    try:
        iface_text = getattr(ctrl, "iface_text", None)
        if iface_text is not None:
            doc_range = iface_text.DocumentRange
            if doc_range is not None:
                raw_doc = doc_range.GetText(-1)
                if raw_doc is not None:
                    return sanitize_text(str(raw_doc))[:2000]
    except Exception:
        pass
    if ctrl_type.lower() in ("edit", "document", "combobox"):
        try:
            raw_txt = ctrl.window_text()
            if raw_txt is not None:
                return sanitize_text(str(raw_txt))[:2000]
        except Exception:
            pass
    return None


def _has_nonempty_selection(ctrl: Any) -> Optional[bool]:
    """Check UIA TextPattern selection state; returns None if TextPattern is unavailable."""
    try:
        iface_text = getattr(ctrl, "iface_text", None)
        if iface_text is None:
            return None
        ranges = iface_text.GetSelection()
        if not ranges:
            return False
        for rng in ranges:
            txt = rng.GetText(-1)
            if txt:
                return True
        return False
    except Exception:
        return None


def _send_unicode_text(text: str) -> bool:
    """Send exact UTF-16 text via Win32 SendInput(KEYEVENTF_UNICODE) without Shift/shortcut parsing."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    input_keyboard = 1
    keyeventf_keyup = 0x0002
    keyeventf_unicode = 0x0004
    vk_return = 0x0D

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

    events: List[_INPUT] = []
    for ch in text:
        if ch == "\n":
            events.append(_INPUT(type=input_keyboard, union=_INPUT_UNION(ki=_KEYBDINPUT(vk_return, 0, 0, 0, 0))))
            events.append(_INPUT(type=input_keyboard, union=_INPUT_UNION(ki=_KEYBDINPUT(vk_return, 0, keyeventf_keyup, 0, 0))))
        else:
            code = ord(ch)
            events.append(_INPUT(type=input_keyboard, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, keyeventf_unicode, 0, 0))))
            events.append(_INPUT(type=input_keyboard, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, keyeventf_unicode | keyeventf_keyup, 0, 0))))

    if not events:
        return True
    arr = (_INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    return sent == len(events)


class DesktopEngineInterface(ABC):
    """Library-agnostic interface for Windows desktop inspection and automation."""

    @abstractmethod
    def list_windows(self, visible_only: bool = True) -> List[WindowInfo]:
        """List available desktop windows and metadata."""

    @abstractmethod
    def select_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
        process_id: Optional[int] = None,
    ) -> WindowInfo:
        """Select an active target window."""

    @abstractmethod
    def focus_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
    ) -> DesktopActionResult:
        """Bring a target window to the foreground and verify focus."""

    @abstractmethod
    def inspect_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
        max_depth: int = 4,
        max_controls: int = 120,
    ) -> DesktopSnapshot:
        """Read-only inspection of a window and its accessibility control hierarchy."""

    @abstractmethod
    def find_controls(
        self,
        *,
        name: Optional[str] = None,
        automation_id: Optional[str] = None,
        control_type: Optional[str] = None,
        role: Optional[str] = None,
        window_title: Optional[str] = None,
        window_handle: Optional[int] = None,
    ) -> List[DesktopControl]:
        """Find matching controls in the active or specified window."""

    @abstractmethod
    def click(self, target: DesktopTargetSpec, double_click: bool = False) -> DesktopActionResult:
        """Click or double-click a semantic desktop control."""

    @abstractmethod
    def type_text(self, text: str, target: DesktopTargetSpec) -> DesktopActionResult:
        """Enter text into a semantic desktop control with read-back verification."""

    @abstractmethod
    def press_key(self, key: str) -> DesktopActionResult:
        """Send a key press or keyboard shortcut to the active desktop window."""

    @abstractmethod
    def scroll(
        self,
        direction: str = "down",
        amount: int = 3,
        target: Optional[DesktopTargetSpec] = None,
    ) -> DesktopActionResult:
        """Scroll the active desktop window or target control."""

    @abstractmethod
    def capture_screenshot(
        self,
        label: str = "desktop",
        window_handle: Optional[int] = None,
        full_screen: bool = True,
        step_id: Optional[str] = None,
    ) -> DesktopActionResult:
        """Capture a screenshot of the desktop or target window and register evidence."""


class WindowsDesktopEngine(DesktopEngineInterface):
    """Windows UI Automation engine implemented with pywinauto."""

    def __init__(
        self,
        paths: AppPaths,
        config: Optional[DesktopConfig] = None,
        run_id: Optional[str] = None,
        reporter: Optional[RunReporter] = None,
        auto_screenshots: bool = True,
    ) -> None:
        self.paths = paths
        self.config = config or DesktopConfig()
        self.run_id = run_id or (reporter.run_id if reporter else generate_run_id(prefix="desktop"))
        self.reporter = reporter
        self.auto_screenshots = auto_screenshots
        self._active_window_handle: Optional[int] = None
        self._active_window_title: Optional[str] = None
        self._desktop: Any = None

    def _ensure_backend(self) -> Any:
        check_windows_support(require_pywinauto=True)
        if self._desktop is None:
            try:
                from pywinauto import Desktop
            except ImportError as exc:
                raise DesktopDependencyError(
                    "pywinauto could not be imported. Install with: pip install pywinauto"
                ) from exc
            backend = self.config.backend if self.config.backend in ("uia", "win32") else "uia"
            self._desktop = Desktop(backend=backend)
        return self._desktop

    def _wrapper_to_window_info(self, win: Any, visible_only: bool = False) -> Optional[WindowInfo]:
        try:
            visible = bool(win.is_visible())
            if visible_only and not visible:
                return None
            title = sanitize_text(str(win.window_text() or ""))
            if visible_only and not title:
                return None
            handle = int(win.handle)
            enabled = bool(win.is_enabled())
            pid = int(win.process_id()) if hasattr(win, "process_id") else None
            cls_name = str(win.class_name() or "") if hasattr(win, "class_name") else None
            elem_info = getattr(win, "element_info", None)
            ctrl_type = str(getattr(elem_info, "control_type", "") or "") or None
            minimized = False
            try:
                minimized = bool(win.is_minimized())
            except Exception:
                pass
            bbox = _rect_to_bbox(win.rectangle()) if hasattr(win, "rectangle") else None
            return WindowInfo(
                handle=handle,
                title=title,
                process_id=pid,
                process_name=_get_process_name(pid),
                class_name=cls_name,
                control_type=ctrl_type,
                visible=visible,
                enabled=enabled,
                minimized=minimized,
                bounding_box=bbox,
            )
        except Exception:
            return None

    def _wrapper_to_control(self, ctrl: Any, depth: int = 0) -> DesktopControl:
        elem_info = getattr(ctrl, "element_info", None)
        ctrl_type = str(getattr(elem_info, "control_type", None) or (ctrl.friendly_class_name() if hasattr(ctrl, "friendly_class_name") else "Control"))
        name = ""
        try:
            name = sanitize_text(str(getattr(elem_info, "name", None) or ctrl.window_text() or ""))
        except Exception:
            pass
        auto_id = getattr(elem_info, "automation_id", None) if elem_info else None
        cls_name = getattr(elem_info, "class_name", None) if elem_info else None
        handle = None
        try:
            h = getattr(elem_info, "handle", None) or (ctrl.handle if hasattr(ctrl, "handle") else None)
            handle = int(h) if h else None
        except Exception:
            pass
        visible = True
        enabled = True
        has_focus = False
        try:
            visible = bool(ctrl.is_visible())
        except Exception:
            pass
        try:
            enabled = bool(ctrl.is_enabled())
        except Exception:
            pass
        try:
            has_focus = bool(ctrl.has_keyboard_focus())
        except Exception:
            pass

        val = _read_control_text(ctrl, ctrl_type)

        bbox = None
        try:
            bbox = _rect_to_bbox(ctrl.rectangle())
        except Exception:
            pass

        props: Dict[str, Any] = {}
        if elem_info:
            for attr in ("framework_id", "process_id", "is_keyboard_focusable"):
                try:
                    v = getattr(elem_info, attr, None)
                    if v is not None:
                        props[attr] = v
                except Exception:
                    pass

        return DesktopControl(
            control_type=ctrl_type,
            name=name,
            automation_id=str(auto_id) if auto_id else None,
            class_name=str(cls_name) if cls_name else None,
            role=ctrl_type,
            value=val,
            handle=handle,
            visible=visible,
            enabled=enabled,
            focusable=bool(props.get("is_keyboard_focusable", False)),
            has_keyboard_focus=has_focus,
            depth=depth,
            bounding_box=bbox,
            properties=props,
        )

    def _resolve_window_wrapper(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
        process_id: Optional[int] = None,
    ) -> Tuple[Any, WindowInfo]:
        desktop = self._ensure_backend()
        target_handle = handle or (None if title or process_id else self._active_window_handle)
        target_title = title or (None if target_handle or process_id else self._active_window_title)

        windows = desktop.windows()
        candidates: List[Tuple[Any, WindowInfo]] = []
        for w in windows:
            info = self._wrapper_to_window_info(w)
            if not info:
                continue
            if target_handle is not None and info.handle == target_handle:
                return w, info
            if process_id is not None and info.process_id == process_id and info.visible:
                candidates.append((w, info))
            elif target_title:
                needle = target_title.strip().lower()
                hay = info.title.strip().lower()
                if needle == hay:
                    return w, info
                if needle in hay and info.visible:
                    candidates.append((w, info))

        if candidates:
            return candidates[0]

        desc = f"handle={target_handle}" if target_handle else f"title='{target_title}'" if target_title else f"pid={process_id}"
        raise WindowNotFoundError(f"Desktop window not found ({desc}).")

    def list_windows(self, visible_only: bool = True) -> List[WindowInfo]:
        desktop = self._ensure_backend()
        result: List[WindowInfo] = []
        for win in desktop.windows():
            info = self._wrapper_to_window_info(win, visible_only=visible_only)
            if not info:
                continue
            result.append(info)
        return result

    def select_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
        process_id: Optional[int] = None,
    ) -> WindowInfo:
        _, info = self._resolve_window_wrapper(title=title, handle=handle, process_id=process_id)
        self._active_window_handle = info.handle
        self._active_window_title = info.title
        return info

    def _try_auto_screenshot(
        self,
        label: str,
        step_id: Optional[str] = None,
        window_handle: Optional[int] = None,
    ) -> Optional[str]:
        """Capture a best-effort step screenshot without breaking the primary desktop action."""
        if not self.auto_screenshots or not self.reporter:
            return None
        resolved_handle = window_handle or self._active_window_handle
        try:
            shot_res = self.capture_screenshot(
                label=label,
                window_handle=resolved_handle,
                full_screen=(resolved_handle is None),
                step_id=step_id,
                record_step=False,
            )
            if shot_res.executed and shot_res.evidence:
                return shot_res.evidence[0].file_path
            if resolved_handle is not None:
                fallback_res = self.capture_screenshot(
                    label=label,
                    window_handle=None,
                    full_screen=True,
                    step_id=step_id,
                    record_step=False,
                )
                if fallback_res.executed and fallback_res.evidence:
                    return fallback_res.evidence[0].file_path
        except Exception as exc:
            self.reporter.record_warning(f"Automatic desktop screenshot '{label}' failed: {exc}", step_id=step_id)
        return None

    def _record_step(
        self,
        action: str,
        target_desc: str,
        result: DesktopActionResult,
        started_monotonic: float,
        screenshot_paths: Optional[List[str]] = None,
    ) -> None:
        if not self.reporter:
            return
        step_id = self.reporter.next_step_id()
        duration_ms = round(max(0.0, (time.monotonic() - started_monotonic) * 1000.0), 2)
        run_dir_resolved = self.reporter.run_dir.resolve()
        all_shot_paths: List[str] = list(screenshot_paths or [])
        if action != "screenshot" and self.auto_screenshots and not all_shot_paths and not result.evidence:
            auto_path = self._try_auto_screenshot(
                f"{action}_after",
                step_id=step_id,
                window_handle=result.window_handle or self._active_window_handle,
            )
            if auto_path:
                all_shot_paths.append(auto_path)
                result.evidence.append(
                    EvidenceReference(
                        evidence_type="screenshot",
                        file_path=auto_path,
                        description=f"Automatic desktop screenshot for {action}",
                    )
                )

        rel_refs: List[str] = []
        for p_str in all_shot_paths:
            try:
                rel_refs.append(str(Path(p_str).resolve().relative_to(run_dir_resolved)).replace("\\", "/"))
            except ValueError:
                rel_refs.append(p_str)
        for ev in result.evidence:
            try:
                rel = str(Path(ev.file_path).resolve().relative_to(run_dir_resolved)).replace("\\", "/")
            except ValueError:
                rel = ev.file_path
            if rel not in rel_refs:
                rel_refs.append(rel)

        if result.verification_status == VerificationStatus.VERIFIED:
            step_status = StepStatus.COMPLETED
            self.reporter.emit_event(
                EventType.ACTION_VERIFIED,
                result.verification_notes,
                step_id=step_id,
                payload={
                    "action": action,
                    "engine": result.engine.value,
                    "target_method": result.target_method,
                    "routing_reason": result.routing_reason,
                    "window_title": result.window_title,
                },
                terminal_tag="VERIFIED",
            )
        elif result.verification_status == VerificationStatus.UNCERTAIN:
            step_status = StepStatus.COMPLETED
            self.reporter.emit_event(
                EventType.VERIFICATION_UNCERTAIN,
                result.verification_notes,
                step_id=step_id,
                payload={
                    "action": action,
                    "engine": result.engine.value,
                    "target_method": result.target_method,
                },
                terminal_tag="UNCERTAIN",
            )
        else:
            step_status = StepStatus.FAILED
            self.reporter.emit_event(
                EventType.ACTION_FAILED,
                result.error_message or result.verification_notes,
                step_id=step_id,
                payload={
                    "action": action,
                    "engine": result.engine.value,
                    "failure_category": result.failure_category.value if result.failure_category else None,
                },
                terminal_tag="FAILED",
                is_error=True,
            )

        rec = StepRecord(
            run_id=self.run_id,
            step_id=step_id,
            action=action,
            target=target_desc,
            page_url=result.window_title,
            status=step_status,
            verification_status=result.verification_status,
            verification_evidence=result.verification_notes,
            duration_ms=duration_ms,
            error_type=result.failure_category.value if result.failure_category else None,
            error_message=result.error_message,
            screenshot_references=rel_refs,
            engine=result.engine.value,
            target_method=result.target_method,
            routing_reason=result.routing_reason,
            window_title=result.window_title,
        )
        self.reporter.record_step(rec)

    def focus_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
    ) -> DesktopActionResult:
        t0 = time.monotonic()
        try:
            win, info = self._resolve_window_wrapper(title=title, handle=handle)
            if info.minimized and hasattr(win, "restore"):
                win.restore()
            win.set_focus()
            time.sleep(max(0.05, self.config.action_delay_ms / 1000.0))
            self._active_window_handle = info.handle
            self._active_window_title = info.title
            fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow())  # type: ignore[attr-defined]
            verified = fg_hwnd == info.handle
            res = DesktopActionResult(
                action="focus_window",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="window_handle" if handle else "window_title",
                dispatched=True,
                executed=True,
                window_title=info.title,
                window_handle=info.handle,
                verification_status=VerificationStatus.VERIFIED if verified else VerificationStatus.UNCERTAIN,
                verification_notes=(
                    f"Window '{info.title}' (handle={info.handle}) focused."
                    if verified
                    else f"Focus requested for '{info.title}', but foreground handle is {fg_hwnd}."
                ),
            )
        except Exception as exc:
            res = DesktopActionResult(
                action="focus_window",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="window_title",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Failed to focus window.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        self._record_step("focus_window", title or str(handle or "active"), res, t0)
        return res

    def inspect_window(
        self,
        title: Optional[str] = None,
        handle: Optional[int] = None,
        max_depth: int = 4,
        max_controls: int = 120,
    ) -> DesktopSnapshot:
        win, info = self._resolve_window_wrapper(title=title, handle=handle)
        controls: List[DesktopControl] = []

        def _walk(node: Any, depth: int) -> None:
            if len(controls) >= max_controls or depth > max_depth:
                return
            try:
                children = node.children()
            except Exception:
                return
            for child in children:
                if len(controls) >= max_controls:
                    break
                controls.append(self._wrapper_to_control(child, depth=depth))
                if depth < max_depth:
                    _walk(child, depth + 1)

        _walk(win, 1)
        return DesktopSnapshot(window=info, controls=controls)

    def _resolve_single_control(
        self,
        *,
        name: Optional[str] = None,
        automation_id: Optional[str] = None,
        control_type: Optional[str] = None,
        role: Optional[str] = None,
        window_title: Optional[str] = None,
        window_handle: Optional[int] = None,
        max_depth: int = 10,
        max_visited: int = 2500,
    ) -> Tuple[Any, DesktopControl, WindowInfo]:
        win, win_info = self._resolve_window_wrapper(title=window_title, handle=window_handle)
        matches: List[Tuple[Any, DesktopControl]] = []
        visited = 0

        def _walk(node: Any, depth: int) -> None:
            nonlocal visited
            if depth > max_depth or len(matches) >= 10 or visited >= max_visited:
                return
            try:
                children = node.children()
            except Exception:
                return
            for child in children:
                if visited >= max_visited or len(matches) >= 10:
                    break
                visited += 1
                ctrl_model = self._wrapper_to_control(child, depth=depth)
                if ctrl_model.matches(
                    name=name,
                    automation_id=automation_id,
                    control_type=control_type,
                    role=role,
                ):
                    matches.append((child, ctrl_model))
                if depth < max_depth:
                    _walk(child, depth + 1)

        _walk(win, 1)
        if not matches and (control_type or role) and (name or automation_id):
            # Refresh/fallback: if strict control_type/role missed after a UI transition, try matching by name/automation_id alone
            relaxed_matches: List[Tuple[Any, DesktopControl]] = []
            visited = 0

            def _walk_relaxed(node: Any, depth: int) -> None:
                nonlocal visited
                if depth > max_depth or len(relaxed_matches) >= 10 or visited >= max_visited:
                    return
                try:
                    children = node.children()
                except Exception:
                    return
                for child in children:
                    if visited >= max_visited or len(relaxed_matches) >= 10:
                        break
                    visited += 1
                    ctrl_model = self._wrapper_to_control(child, depth=depth)
                    if ctrl_model.matches(name=name, automation_id=automation_id):
                        relaxed_matches.append((child, ctrl_model))
                    if depth < max_depth:
                        _walk_relaxed(child, depth + 1)

            _walk_relaxed(win, 1)
            visible_relaxed = [m for m in relaxed_matches if m[1].visible and m[1].enabled]
            if len(visible_relaxed) == 1:
                matches = visible_relaxed
            elif len(relaxed_matches) == 1:
                matches = relaxed_matches

        if not matches:
            raise ControlNotFoundError(
                f"No UI Automation control found matching name={name!r}, automation_id={automation_id!r}, control_type={control_type!r}."
            )
        # Prefer exact name/automation_id visible enabled match if multiple
        if len(matches) > 1:
            exact = [
                m for m in matches
                if (automation_id and m[1].automation_id == automation_id)
                or (name and m[1].name.strip().lower() == name.strip().lower())
            ]
            visible_exact = [m for m in exact if m[1].visible and m[1].enabled]
            if len(visible_exact) == 1:
                return visible_exact[0][0], visible_exact[0][1], win_info
            if len(exact) == 1:
                return exact[0][0], exact[0][1], win_info
            raise ControlNotFoundError(
                f"Ambiguous desktop control match: found {len(matches)} controls for name={name!r}, automation_id={automation_id!r}."
            )
        return matches[0][0], matches[0][1], win_info

    def find_controls(
        self,
        *,
        name: Optional[str] = None,
        automation_id: Optional[str] = None,
        control_type: Optional[str] = None,
        role: Optional[str] = None,
        window_title: Optional[str] = None,
        window_handle: Optional[int] = None,
    ) -> List[DesktopControl]:
        snapshot = self.inspect_window(title=window_title, handle=window_handle, max_depth=8, max_controls=200)
        return [
            c for c in snapshot.controls
            if c.matches(name=name, automation_id=automation_id, control_type=control_type, role=role)
        ]

    def _snapshot_click_state(self, handle: int) -> Dict[str, Any]:
        """Capture window controls, title, foreground HWND, and visible top-level windows for click verification."""
        top_windows: set[tuple[int, str]] = set()
        try:
            top_windows = {(w.handle, w.title) for w in self.list_windows(visible_only=True)}
        except Exception:
            pass
        fg_hwnd: Optional[int] = None
        if sys.platform == "win32":
            try:
                fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow())  # type: ignore[attr-defined]
            except Exception:
                fg_hwnd = None
        try:
            snap = self.inspect_window(handle=handle, max_depth=6, max_controls=120)
            sig = [
                (c.control_type, c.name, c.value, c.has_keyboard_focus, c.depth)
                for c in snap.controls[:40]
            ]
            return {
                "window_closed": False,
                "title": snap.window.title,
                "count": len(snap.controls),
                "sig": sig,
                "controls": snap.controls,
                "top_windows": top_windows,
                "fg_hwnd": fg_hwnd,
            }
        except WindowNotFoundError:
            return {
                "window_closed": True,
                "title": None,
                "count": 0,
                "sig": [],
                "controls": [],
                "top_windows": top_windows,
                "fg_hwnd": fg_hwnd,
            }

    @staticmethod
    def _has_click_state_changed(
        before: Dict[str, Any],
        after: Dict[str, Any],
        target_ctrl: DesktopControl,
    ) -> bool:
        if after["window_closed"] != before["window_closed"]:
            return True
        if after["title"] != before["title"]:
            return True
        if after["count"] != before["count"] or after["sig"] != before["sig"]:
            return True
        if after["top_windows"] and before["top_windows"] and after["top_windows"] != before["top_windows"]:
            return True
        if after["fg_hwnd"] and before["fg_hwnd"] and after["fg_hwnd"] != before["fg_hwnd"]:
            return True
        if target_ctrl.name and before["controls"] and not after["window_closed"]:
            still_present = any(
                c.matches(
                    name=target_ctrl.name,
                    automation_id=target_ctrl.automation_id,
                    control_type=target_ctrl.control_type,
                )
                for c in after["controls"]
            )
            if not still_present:
                return True
        return False

    def click(self, target: DesktopTargetSpec, double_click: bool = False) -> DesktopActionResult:
        t0 = time.monotonic()
        action_name = "double_click" if double_click else "click"
        try:
            ctrl, ctrl_model, win_info = self._resolve_single_control(
                name=target.name,
                automation_id=target.automation_id,
                control_type=target.control_type,
                role=target.role,
                window_title=target.window_title,
                window_handle=target.window_handle,
            )
            if not ctrl_model.visible:
                raise DesktopError(f"Control '{ctrl_model.name or ctrl_model.control_type}' is not visible.")
            if not ctrl_model.enabled:
                raise DesktopError(f"Control '{ctrl_model.name or ctrl_model.control_type}' is disabled.")

            before_state = self._snapshot_click_state(win_info.handle)
            if double_click and hasattr(ctrl, "double_click_input"):
                ctrl.double_click_input()
            elif hasattr(ctrl, "invoke") and not double_click and ctrl_model.control_type in ("Button", "MenuItem"):
                try:
                    ctrl.invoke()
                except Exception:
                    ctrl.click_input()
            else:
                ctrl.click_input()

            time.sleep(max(0.05, self.config.action_delay_ms / 1000.0))
            after_state = self._snapshot_click_state(win_info.handle)
            changed = self._has_click_state_changed(before_state, after_state, ctrl_model)
            if not changed:
                settle_deadline = time.monotonic() + 0.6
                while time.monotonic() < settle_deadline:
                    time.sleep(0.15)
                    after_state = self._snapshot_click_state(win_info.handle)
                    changed = self._has_click_state_changed(before_state, after_state, ctrl_model)
                    if changed:
                        break

            result_title = after_state["title"] or win_info.title
            result_handle = win_info.handle
            new_windows = after_state["top_windows"] - before_state["top_windows"]
            if new_windows:
                fg = after_state["fg_hwnd"]
                fg_match = next((w for w in new_windows if w[0] == fg), None)
                chosen = fg_match or next(iter(new_windows))
                result_handle, result_title = chosen
                self._active_window_handle = result_handle
                self._active_window_title = result_title
            elif after_state["title"] and after_state["title"] != win_info.title:
                self._active_window_title = after_state["title"]

            res = DesktopActionResult(
                action=action_name,
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=True,
                window_title=result_title,
                window_handle=result_handle,
                control=ctrl_model,
                verification_status=VerificationStatus.VERIFIED if changed else VerificationStatus.UNCERTAIN,
                verification_notes=(
                    f"{action_name} executed on '{ctrl_model.name or ctrl_model.control_type}' and window state changed."
                    if changed
                    else f"{action_name} dispatched on '{ctrl_model.name or ctrl_model.control_type}', but no UI state change was detected."
                ),
            )
        except ControlNotFoundError as exc:
            res = DesktopActionResult(
                action=action_name,
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=False,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target control not found or ambiguous.",
                error_message=str(exc),
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )
        except Exception as exc:
            res = DesktopActionResult(
                action=action_name,
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Desktop {action_name} failed.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        self._record_step(action_name, target.describe(), res, t0)
        return res

    def type_text(self, text: str, target: DesktopTargetSpec) -> DesktopActionResult:
        t0 = time.monotonic()
        masked = redact_typed_input(text)
        try:
            ctrl, ctrl_model, win_info = self._resolve_single_control(
                name=target.name,
                automation_id=target.automation_id,
                control_type=target.control_type,
                role=target.role,
                window_title=target.window_title,
                window_handle=target.window_handle,
            )
            if not ctrl_model.visible or not ctrl_model.enabled:
                raise DesktopError(f"Control '{ctrl_model.name or ctrl_model.control_type}' is not interactive.")

            used_set_edit = False
            if hasattr(ctrl, "set_edit_text"):
                try:
                    ctrl.set_edit_text(text)
                    used_set_edit = True
                except Exception:
                    used_set_edit = False
            if not used_set_edit:
                if hasattr(ctrl, "set_focus"):
                    try:
                        ctrl.set_focus()
                    except Exception:
                        ctrl.click_input()
                else:
                    ctrl.click_input()
                time.sleep(0.05)
                if not _send_unicode_text(text):
                    ctrl.type_keys(text, with_spaces=True, set_foreground=True)

            time.sleep(max(0.08, self.config.action_delay_ms / 1000.0))
            updated = self._wrapper_to_control(ctrl, depth=ctrl_model.depth)
            observed_raw = updated.value
            expected_norm = _normalize_text_for_compare(text)
            observed_norm = _normalize_text_for_compare(observed_raw) if observed_raw is not None else None

            if observed_norm is None:
                ver_status = VerificationStatus.UNCERTAIN
                ver_notes = f"Dispatched text entry ({masked}), but control does not expose readable text for verification."
                err_msg = None
                fail_cat = None
            elif observed_norm == expected_norm:
                ver_status = VerificationStatus.VERIFIED
                ver_notes = f"Entered exact text ({masked}) into '{ctrl_model.name or ctrl_model.control_type}' and verified read-back match."
                err_msg = None
                fail_cat = None
            elif expected_norm and expected_norm in observed_norm:
                ver_status = VerificationStatus.UNCERTAIN
                ver_notes = (
                    f"Entered text ({masked}) appears inside '{ctrl_model.name or ctrl_model.control_type}', "
                    "but full control content does not exactly match expected text."
                )
                err_msg = None
                fail_cat = None
            else:
                ver_status = VerificationStatus.FAILED
                ver_notes = (
                    f"Text verification failed on '{ctrl_model.name or ctrl_model.control_type}': "
                    f"expected {masked}, but observed content did not match."
                )
                err_msg = f"Entered text mismatch on '{ctrl_model.name or ctrl_model.control_type}'."
                fail_cat = FailureCategory.VERIFICATION_FAILURE

            res = DesktopActionResult(
                action="type",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=True,
                window_title=win_info.title,
                window_handle=win_info.handle,
                control=updated,
                verification_status=ver_status,
                verification_notes=ver_notes,
                error_message=err_msg,
                failure_category=fail_cat,
            )
        except ControlNotFoundError as exc:
            res = DesktopActionResult(
                action="type",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=False,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target input control not found.",
                error_message=str(exc),
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )
        except Exception as exc:
            res = DesktopActionResult(
                action="type",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Desktop text entry failed.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        self._record_step("type", target.describe(), res, t0)
        return res

    def press_key(self, key: str) -> DesktopActionResult:
        t0 = time.monotonic()
        try:
            self._ensure_backend()
            win, win_info = self._resolve_window_wrapper()
            before_snap = self.inspect_window(handle=win_info.handle, max_depth=3, max_controls=50)
            from pywinauto.keyboard import send_keys

            seq = _normalize_pywinauto_keys(key)
            if not seq:
                raise DesktopError("Empty key sequence.")
            win.set_focus()
            send_keys(seq)
            time.sleep(max(0.05, self.config.action_delay_ms / 1000.0))
            after_snap = self.inspect_window(handle=win_info.handle, max_depth=3, max_controls=50)
            selection_verified = False
            if key.strip().lower() in ("ctrl+a", "^a"):
                try:
                    for desc in win.descendants():
                        if _has_nonempty_selection(desc) is True:
                            selection_verified = True
                            break
                except Exception:
                    pass
            changed = (
                selection_verified
                or after_snap.window.title != before_snap.window.title
                or len(after_snap.controls) != len(before_snap.controls)
                or [(c.name, c.value, c.has_keyboard_focus) for c in after_snap.controls[:20]]
                != [(c.name, c.value, c.has_keyboard_focus) for c in before_snap.controls[:20]]
            )
            res = DesktopActionResult(
                action="key",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=True,
                window_title=win_info.title,
                window_handle=win_info.handle,
                verification_status=VerificationStatus.VERIFIED if changed else VerificationStatus.UNCERTAIN,
                verification_notes=(
                    f"Key '{key}' sent to '{win_info.title}' and UI state changed."
                    if changed
                    else f"Key '{key}' sent to '{win_info.title}', but no UI state change was detected."
                ),
            )
        except Exception as exc:
            res = DesktopActionResult(
                action="key",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Key '{key}' failed.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        self._record_step("key", key, res, t0)
        return res

    def scroll(
        self,
        direction: str = "down",
        amount: int = 3,
        target: Optional[DesktopTargetSpec] = None,
    ) -> DesktopActionResult:
        t0 = time.monotonic()
        try:
            self._ensure_backend()
            win, win_info = self._resolve_window_wrapper(
                title=target.window_title if target else None,
                handle=target.window_handle if target else None,
            )
            wheel_dist = abs(int(amount))
            if direction.strip().lower() in ("down", "bottom"):
                wheel_dist = -wheel_dist

            coords: Optional[Tuple[int, int]] = None
            if target and target.has_semantic_locator():
                _, ctrl_model, _ = self._resolve_single_control(
                    name=target.name,
                    automation_id=target.automation_id,
                    control_type=target.control_type,
                    role=target.role,
                    window_title=win_info.title,
                    window_handle=win_info.handle,
                )
                if ctrl_model.bounding_box:
                    coords = (ctrl_model.bounding_box.center_x, ctrl_model.bounding_box.center_y)
            if coords is None and win_info.bounding_box:
                coords = (win_info.bounding_box.center_x, win_info.bounding_box.center_y)
            if coords is None:
                raise DesktopError("Cannot determine scroll target coordinates from window bounds.")

            from pywinauto import mouse

            mouse.scroll(coords=coords, wheel_dist=wheel_dist)
            time.sleep(max(0.05, self.config.action_delay_ms / 1000.0))
            res = DesktopActionResult(
                action="scroll",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=True,
                window_title=win_info.title,
                window_handle=win_info.handle,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Scrolled {direction} ({amount}) in '{win_info.title}'.",
            )
        except Exception as exc:
            res = DesktopActionResult(
                action="scroll",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="semantic_uia",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Desktop scroll failed.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        self._record_step("scroll", f"{direction} ({amount})", res, t0)
        return res

    def capture_screenshot(
        self,
        label: str = "desktop",
        window_handle: Optional[int] = None,
        full_screen: bool = True,
        step_id: Optional[str] = None,
        record_step: bool = True,
    ) -> DesktopActionResult:
        t0 = time.monotonic()
        try:
            check_windows_support(require_pywinauto=False)
            bbox_tuple: Optional[Tuple[int, int, int, int]] = None
            win_title: Optional[str] = None
            resolved_handle = window_handle or (None if full_screen else self._active_window_handle)

            if not full_screen and resolved_handle is not None:
                _, info = self._resolve_window_wrapper(handle=resolved_handle)
                win_title = info.title
                if info.bounding_box and info.bounding_box.width > 0 and info.bounding_box.height > 0:
                    b = info.bounding_box
                    bbox_tuple = (b.x, b.y, b.x + b.width, b.y + b.height)

            img = capture_pil_screenshot(bbox=bbox_tuple)
            shots_dir = self.paths.get_run_screenshots_dir(self.run_id)
            shots_dir.mkdir(parents=True, exist_ok=True)
            safe_lbl = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (label or "desktop"))[:32]
            fname = f"{step_id or 'desktop'}_{safe_lbl}_{int(time.time() * 1000)}.png"
            file_path = shots_dir / fname
            img.save(str(file_path), format="PNG")
            byte_size = file_path.stat().st_size

            if self.reporter:
                self.reporter.register_screenshot(
                    file_path=file_path,
                    label=label,
                    full_page=full_screen,
                    byte_size=byte_size,
                    step_id=step_id,
                    page_url=win_title,
                )

            evidence = EvidenceReference(
                evidence_type="screenshot",
                file_path=str(file_path),
                description=f"Desktop screenshot ({img.width}x{img.height}, {byte_size} bytes)",
                metadata={"width": img.width, "height": img.height, "window_handle": resolved_handle},
            )
            res = DesktopActionResult(
                action="screenshot",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="screen_capture",
                dispatched=True,
                executed=True,
                window_title=win_title,
                window_handle=resolved_handle,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Saved desktop screenshot ({img.width}x{img.height}) to {file_path.name}.",
                evidence=[evidence],
                data={"file_path": str(file_path), "width": img.width, "height": img.height},
            )
        except Exception as exc:
            res = DesktopActionResult(
                action="screenshot",
                engine=EngineType.WINDOWS_DESKTOP,
                target_method="screen_capture",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Desktop screenshot capture failed.",
                error_message=str(exc),
                failure_category=FailureCategory.DESKTOP_ENGINE_FAILURE,
            )
        if record_step:
            self._record_step("screenshot", label, res, t0)
        return res

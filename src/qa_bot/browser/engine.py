"""High-level reusable BrowserEngine built directly on CDP over WebSocket."""

import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import uuid

from qa_bot.browser.cdp_client import CDPClient, discover_targets
from qa_bot.browser.exceptions import (
    BrowserError,
    CDPConnectionError,
    CDPProtocolError,
    CDPTimeoutError,
)
from qa_bot.browser.launcher import (
    BrowserLaunchOptions,
    BrowserProcessManager,
    BrowserSessionInfo,
    is_process_running,
)
from qa_bot.browser.models import (
    ActionResult,
    BoundingBox,
    BrowserTarget,
    DOMSnapshot,
    DownloadRecord,
    ElementInfo,
    FrameInfo,
    NavigationItem,
    ScreenshotResult,
)
from qa_bot.config.settings import BrowserConfig
from qa_bot.core.models import EvidenceReference, StepRecord
from qa_bot.core.run_id import generate_run_id
from qa_bot.core.status import EventType, FailureCategory, RunStatus, StepStatus, VerificationStatus
from qa_bot.logging.setup import get_logger
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import redact_typed_input, sanitize_text
from qa_bot.reporting.service import RunReporter

logger = get_logger("browser.engine")

# Key mapping for CDP Input.dispatchKeyEvent
_SPECIAL_KEYS: Dict[str, Tuple[str, str, int]] = {
    "enter": ("Enter", "Enter", 13),
    "return": ("Enter", "Enter", 13),
    "tab": ("Tab", "Tab", 9),
    "escape": ("Escape", "Escape", 27),
    "esc": ("Escape", "Escape", 27),
    "backspace": ("Backspace", "Backspace", 8),
    "delete": ("Delete", "Delete", 46),
    "space": (" ", "Space", 32),
    "arrowup": ("ArrowUp", "ArrowUp", 38),
    "up": ("ArrowUp", "ArrowUp", 38),
    "arrowdown": ("ArrowDown", "ArrowDown", 40),
    "down": ("ArrowDown", "ArrowDown", 40),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37),
    "left": ("ArrowLeft", "ArrowLeft", 37),
    "arrowright": ("ArrowRight", "ArrowRight", 39),
    "right": ("ArrowRight", "ArrowRight", 39),
    "home": ("Home", "Home", 36),
    "end": ("End", "End", 35),
    "pageup": ("PageUp", "PageUp", 33),
    "pagedown": ("PageDown", "PageDown", 34),
}

_MODIFIER_BITS = {
    "alt": 1,
    "ctrl": 2,
    "control": 2,
    "meta": 4,
    "cmd": 4,
    "shift": 8,
}

# Shared JavaScript helpers injected via Runtime.evaluate (no external wrappers)
_JS_ELEMENT_SERIALIZER = r"""
function __qaInspectElement(el) {
    if (!el || el.nodeType !== 1) return null;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    const visible = (
        style.display !== 'none' &&
        style.visibility !== 'hidden' &&
        parseFloat(style.opacity || '1') > 0 &&
        rect.width > 0 &&
        rect.height > 0
    );
    const ariaDisabled = el.getAttribute('aria-disabled');
    const enabled = !el.disabled && ariaDisabled !== 'true';
    const tag = el.tagName.toLowerCase();
    const editable = (
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'select' ||
        el.isContentEditable === true
    );

    const attrs = {};
    for (let i = 0; i < el.attributes.length; i++) {
        const a = el.attributes[i];
        attrs[a.name] = a.value;
    }

    let role = el.getAttribute('role');
    if (!role) {
        if (tag === 'a' && el.hasAttribute('href')) role = 'link';
        else if (tag === 'button') role = 'button';
        else if (tag === 'input') {
            const t = (el.getAttribute('type') || 'text').toLowerCase();
            if (t === 'checkbox') role = 'checkbox';
            else if (t === 'radio') role = 'radio';
            else if (t === 'submit' || t === 'button' || t === 'reset') role = 'button';
            else role = 'textbox';
        } else if (tag === 'textarea') role = 'textbox';
        else if (tag === 'select') role = 'combobox';
        else if (/^h[1-6]$/.test(tag)) role = 'heading';
    }

    function buildSelector(node) {
        if (node.id) {
            return '#' + CSS.escape(node.id);
        }
        const tagName = node.tagName.toLowerCase();
        const attrCandidates = ['data-testid', 'data-test', 'data-qa', 'name', 'aria-label', 'placeholder'];
        for (const attrName of attrCandidates) {
            const val = node.getAttribute && node.getAttribute(attrName);
            if (val && val.length <= 80 && !/[\r\n"\\]/.test(val)) {
                const cand = tagName + '[' + attrName + '="' + val + '"]';
                try {
                    if (document.querySelectorAll(cand).length === 1) {
                        return cand;
                    }
                } catch (e) {}
            }
        }
        if (tagName === 'a') {
            const hrefVal = node.getAttribute && node.getAttribute('href');
            if (hrefVal && hrefVal.length <= 100 && !/[\r\n"\\]/.test(hrefVal)) {
                const hrefCand = 'a[href="' + hrefVal + '"]';
                try {
                    if (document.querySelectorAll(hrefCand).length === 1) {
                        return hrefCand;
                    }
                } catch (e) {}
            }
        }
        const parts = [];
        let cur = node;
        let depth = 0;
        while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'html' && depth < 5) {
            let part = cur.tagName.toLowerCase();
            if (cur.id) {
                parts.unshift('#' + CSS.escape(cur.id));
                break;
            }
            let sibling = cur;
            let nth = 1;
            while (sibling.previousElementSibling) {
                sibling = sibling.previousElementSibling;
                if (sibling.tagName === cur.tagName) nth++;
            }
            if (nth > 1) part += ':nth-of-type(' + nth + ')';
            parts.unshift(part);
            const joined = parts.join(' > ');
            try {
                if (depth >= 1 && document.querySelectorAll(joined).length === 1) {
                    return joined;
                }
            } catch (e) {}
            cur = cur.parentElement;
            depth++;
        }
        return parts.join(' > ');
    }

    const rawText = (el.innerText || el.textContent || el.value || '').trim().replace(/\s+/g, ' ');
    const imgAlt = el.querySelector && el.querySelector('img[alt]') ? (el.querySelector('img[alt]').getAttribute('alt') || '') : '';
    let ariaLabelledText = '';
    if (attrs['aria-labelledby']) {
        ariaLabelledText = attrs['aria-labelledby']
            .split(/\s+/)
            .map(id => {
                const ref = document.getElementById(id);
                return ref ? (ref.innerText || ref.textContent || '').trim() : '';
            })
            .filter(Boolean)
            .join(' ');
    }
    let labelText = '';
    if (editable) {
        if (el.labels && el.labels.length > 0) {
            labelText = Array.from(el.labels).map(l => (l.innerText || l.textContent || '').trim()).filter(Boolean).join(' ');
        } else if (el.id) {
            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
            if (lbl) labelText = (lbl.innerText || lbl.textContent || '').trim();
        }
        if (!labelText && el.closest) {
            const parentLbl = el.closest('label');
            if (parentLbl) labelText = (parentLbl.innerText || parentLbl.textContent || '').trim();
        }
        if (!labelText && el.parentElement) {
            let wrap = el.parentElement;
            for (let up = 0; up < 2 && wrap && !labelText; up++) {
                const editablesInWrap = wrap.querySelectorAll('input, textarea, select');
                if (editablesInWrap.length === 1) {
                    const lbl = wrap.querySelector('label');
                    if (lbl) labelText = (lbl.innerText || lbl.textContent || '').trim();
                }
                wrap = wrap.parentElement;
            }
        }
    }
    const accessibleName = (
        attrs['aria-label'] ||
        ariaLabelledText ||
        labelText ||
        attrs['placeholder'] ||
        attrs['title'] ||
        rawText ||
        imgAlt ||
        ''
    ).trim().replace(/\s+/g, ' ').slice(0, 200);

    const inNavContainer = !!(el.closest && el.closest('nav, [role="navigation"], [role="menubar"], [role="menu"], [role="tablist"], header'));
    const rawHref = (tag === 'a' && el.getAttribute('href')) ? el.getAttribute('href').trim() : '';
    const routeAttr = attrs['data-href'] || attrs['data-to'] || attrs['to'] || '';
    let navDestination = null;
    if (rawHref && !rawHref.startsWith('mailto:') && !rawHref.startsWith('tel:') && !rawHref.startsWith('javascript:') && rawHref !== '#') {
        try {
            navDestination = new URL(rawHref, window.location.href).href;
        } catch (e) {
            navDestination = rawHref;
        }
    } else if (routeAttr && !routeAttr.startsWith('javascript:')) {
        try {
            navDestination = new URL(routeAttr, window.location.href).href;
        } catch (e) {
            navDestination = routeAttr;
        }
    }

    const inputTypeAttr = (attrs['type'] || '').toLowerCase();
    const inForm = !!(el.closest && el.closest('form'));
    const isNavRole = role === 'link' || role === 'menuitem' || role === 'tab';
    const isNav = Boolean(
        (tag === 'a' && navDestination) ||
        (isNavRole && !editable && tag !== 'input') ||
        (inNavContainer && (tag === 'button' || role === 'button' || el.hasAttribute('onclick')) && inputTypeAttr !== 'submit' && !inForm)
    );

    return {
        tag: tag,
        text: rawText.slice(0, 300),
        accessible_name: accessibleName,
        is_navigation: isNav,
        nav_destination: navDestination,
        attributes: attrs,
        role: role || null,
        visible: visible,
        enabled: enabled,
        editable: editable,
        bounding_box: {
            x: rect.x,
            y: rect.y,
            width: rect.width,
            height: rect.height
        },
        selector: buildSelector(el),
        value: (typeof el.value === 'string') ? el.value : null
    };
}
"""


def _is_valid_navigation_url(url: str) -> bool:
    """Allow http, https, file, and about:blank URLs."""
    if not url:
        return False
    if url == "about:blank":
        return True
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https"):
        return bool(parsed.netloc)
    if parsed.scheme == "file":
        return bool(parsed.path)
    return False


class BrowserEngine:
    """Reusable browser automation engine backed by direct CDP over WebSocket."""

    def __init__(
        self,
        paths: AppPaths,
        config: Optional[BrowserConfig] = None,
        run_id: Optional[str] = None,
        reporter: Optional[RunReporter] = None,
        auto_screenshots: bool = True,
    ) -> None:
        self.paths = paths
        self.config = config or BrowserConfig()
        self.run_id = run_id or (reporter.run_id if reporter else generate_run_id(prefix="browser"))
        self.reporter = reporter
        self.auto_screenshots = auto_screenshots
        self._process_manager = BrowserProcessManager(paths)
        self._client: Optional[CDPClient] = None
        self._session_info: Optional[BrowserSessionInfo] = None
        self._active_target_id: Optional[str] = None
        self._step_counter = 0
        self._last_url: Optional[str] = None
        self._session_healthy: bool = True
        self._downloads: Dict[str, DownloadRecord] = {}
        self._download_dir: Optional[Path] = None

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    @property
    def is_session_healthy(self) -> bool:
        return self._session_healthy and self.is_connected

    @property
    def session_info(self) -> Optional[BrowserSessionInfo]:
        return self._session_info

    def start(self, initial_url: str = "about:blank") -> BrowserSessionInfo:
        """Launch a new QA Bot-managed Chrome/Edge instance and connect via CDP."""
        if self.reporter:
            self.reporter.start_run(initial_url=initial_url if initial_url != "about:blank" else None)
            if self.reporter.cancel_event and self.reporter.cancel_event.is_set():
                raise BrowserError("Browser startup cancelled by user or caller.")

        options = BrowserLaunchOptions(
            channel=self.config.channel,
            executable_path=self.config.executable_path,
            headless=self.config.headless,
            cdp_port=self.config.cdp_port,
            startup_timeout_seconds=self.config.startup_timeout_seconds,
            initial_url="about:blank",
        )
        try:
            self._session_info = self._process_manager.launch(options, run_id=self.run_id)
            self._connect_to_first_page(self._session_info.port)
        except Exception as exc:
            if self.reporter:
                self.reporter.finalize(status=RunStatus.FAILED, error_summary=str(exc))
            raise

        if self.reporter:
            self.reporter.record_browser_launched(
                channel=self._session_info.channel,
                pid=self._session_info.pid,
                port=self._session_info.port,
                headless=self.config.headless,
            )

        cancelled = self.reporter and self.reporter.cancel_event and self.reporter.cancel_event.is_set()
        if initial_url and initial_url != "about:blank" and not cancelled:
            self.navigate(initial_url)
        return self._session_info

    def attach_to_active(self) -> bool:
        """Attach to an already running QA Bot browser session if available."""
        info = self._process_manager.get_active_session()
        if not info:
            return False
        self._session_info = info
        self.run_id = info.run_id
        self._connect_to_first_page(info.port)
        return True

    def _try_auto_screenshot(self, label: str, step_id: Optional[str] = None) -> Optional[str]:
        """Capture a best-effort screenshot without breaking the primary action on capture error."""
        if not self.auto_screenshots or not self.is_connected:
            return None
        try:
            shot_res = self.capture_screenshot(label=label, full_page=False, step_id=step_id)
            if shot_res.evidence:
                return shot_res.evidence[0].file_path
        except Exception as exc:
            if self.reporter:
                self.reporter.record_warning(f"Automatic screenshot '{label}' failed: {exc}", step_id=step_id)
        return None

    def _record_action_outcome(
        self,
        step_id: str,
        action: str,
        target: Optional[str],
        result: ActionResult,
        started_monotonic: float,
        screenshot_paths: Optional[List[str]] = None,
    ) -> None:
        """Emit verification events and persist a sanitized StepRecord to RunReporter."""
        if not self.reporter:
            return

        duration_ms = round(max(0.0, (time.monotonic() - started_monotonic) * 1000.0), 2)
        page_url = result.after_url or result.before_url or self._last_url
        if page_url:
            self._last_url = page_url

        rel_refs: List[str] = []
        run_dir_resolved = self.reporter.run_dir.resolve()
        for p_str in (screenshot_paths or []):
            try:
                rel_refs.append(str(Path(p_str).resolve().relative_to(run_dir_resolved)).replace("\\", "/"))
            except ValueError:
                rel_refs.append(p_str)
        for ev in result.evidence:
            try:
                rel_refs.append(str(Path(ev.file_path).resolve().relative_to(run_dir_resolved)).replace("\\", "/"))
            except ValueError:
                rel_refs.append(ev.file_path)

        if result.verification_status == VerificationStatus.VERIFIED:
            step_status = StepStatus.COMPLETED
            self.reporter.emit_event(
                EventType.ACTION_VERIFIED,
                f"{result.verification_notes}" + (f" ({page_url})" if page_url else ""),
                step_id=step_id,
                payload={"action": action, "page_url": page_url},
                terminal_tag="VERIFIED",
            )
        elif result.verification_status == VerificationStatus.UNCERTAIN:
            step_status = StepStatus.COMPLETED
            self.reporter.emit_event(
                EventType.VERIFICATION_UNCERTAIN,
                f"{result.verification_notes}" + (f" ({page_url})" if page_url else ""),
                step_id=step_id,
                payload={"action": action, "page_url": page_url},
                terminal_tag="UNCERTAIN",
            )
        else:
            step_status = StepStatus.FAILED
            self.reporter.emit_event(
                EventType.ACTION_FAILED,
                result.error_message or result.verification_notes,
                step_id=step_id,
                payload={"action": action, "page_url": page_url},
                terminal_tag="FAILED",
                is_error=True,
            )

        step_rec = StepRecord(
            run_id=self.run_id,
            step_id=step_id,
            action=action,
            target=target,
            page_url=page_url,
            status=step_status,
            verification_status=result.verification_status,
            verification_evidence=result.verification_notes,
            duration_ms=duration_ms,
            error_type=result.failure_category.value if result.failure_category else None,
            error_message=result.error_message,
            screenshot_references=rel_refs,
        )
        self.reporter.record_step(step_rec)

    def _run_reported_action(
        self,
        action: str,
        target_desc: Optional[str],
        fn: Any,
        capture_before_after: bool = False,
    ) -> ActionResult:
        """Execute a browser action with step events, optional screenshots, and StepRecord persistence."""
        if not self.reporter:
            return fn()

        step_id = self.reporter.next_step_id()
        t0 = time.monotonic()
        step_label = f"{action.capitalize()}" + (f": {target_desc}" if target_desc else "")
        self.reporter.emit_event(
            EventType.STEP_STARTED,
            step_label,
            step_id=step_id,
            payload={"action": action, "target": target_desc},
            terminal_tag=f"STEP {step_id.split('_')[-1]}",
        )

        shots: List[str] = []
        if capture_before_after:
            before_shot = self._try_auto_screenshot(f"{action}_before", step_id=step_id)
            if before_shot:
                shots.append(before_shot)

        self.reporter.emit_event(
            EventType.ACTION_DISPATCHED,
            f"Dispatching {action}" + (f" on {target_desc}" if target_desc else ""),
            step_id=step_id,
        )

        result: ActionResult = fn()

        if capture_before_after or result.verification_status in (
            VerificationStatus.FAILED,
            VerificationStatus.UNCERTAIN,
        ):
            suffix = "after" if result.verification_status == VerificationStatus.VERIFIED else result.verification_status.value
            after_shot = self._try_auto_screenshot(f"{action}_{suffix}", step_id=step_id)
            if after_shot:
                shots.append(after_shot)

        self._record_action_outcome(step_id, action, target_desc, result, t0, shots)
        return result

    def _select_page_target(self, targets: List[BrowserTarget]) -> BrowserTarget:
        """Select the most appropriate attachable page target."""
        page_targets = [t for t in targets if t.target_type == "page" and t.ws_url]
        if not page_targets:
            port = self._session_info.port if self._session_info else "?"
            raise CDPConnectionError(f"No attachable page targets found on CDP port {port}.")

        if self._active_target_id:
            for t in page_targets:
                if t.target_id == self._active_target_id:
                    return t

        if self._last_url:
            for t in page_targets:
                if t.url == self._last_url:
                    return t

        for t in page_targets:
            if not t.url.startswith(("chrome://", "edge://", "devtools://")):
                return t

        return page_targets[0]

    def _connect_to_first_page(self, port: int) -> None:
        """Discover page targets on the local port and connect to the best active page."""
        targets = discover_targets(port, timeout=3.0)
        target = self._select_page_target(targets)
        self._connect_to_target(target)

    def _connect_to_target(self, target: BrowserTarget) -> None:
        """Connect CDPClient to a specific target WebSocket URL and enable domains."""
        if not target.ws_url:
            raise CDPConnectionError(f"Target '{target.target_id}' does not expose a WebSocket URL.")
        if self._client is not None:
            self._client.close()

        client = CDPClient(target.ws_url, default_timeout=float(self.config.default_timeout_seconds))
        client.connect(timeout=10.0)
        self._client = client
        self._active_target_id = target.target_id
        self._session_healthy = True

        # Enable core CDP domains
        client.send_command("Page.enable")
        client.send_command("DOM.enable")
        client.send_command("Runtime.enable")

        def _on_js_dialog(_method: str, params: Dict[str, Any]) -> None:
            dlg_type = str(params.get("type") or "alert")
            dlg_msg = sanitize_text(str(params.get("message") or ""))[:200]
            logger.warning("Browser JS dialog opened (%s): %s", dlg_type, dlg_msg)
            if self.reporter:
                self.reporter.record_warning(f"Browser {dlg_type} dialog opened: {dlg_msg}")

        client.on_event("Page.javascriptDialogOpening", _on_js_dialog)
        client.on_event("Page.downloadWillBegin", self._on_download_will_begin)
        client.on_event("Page.downloadProgress", self._on_download_progress)
        try:
            self.configure_downloads()
        except Exception as exc:
            logger.debug("Download behavior configuration skipped/failed: %s", exc)

    def list_targets(self) -> List[BrowserTarget]:
        """List all discoverable browser targets (tabs, pages)."""
        if not self._session_info:
            raise BrowserError("Browser is not started or attached.")
        return discover_targets(self._session_info.port, timeout=3.0)

    def switch_target(self, target_id: str) -> BrowserTarget:
        """Switch active CDP session to another tab/target by ID."""
        targets = self.list_targets()
        for t in targets:
            if t.target_id == target_id:
                self._connect_to_target(t)
                return t
        raise BrowserError(f"Target '{target_id}' not found.")

    def _ensure_client(self) -> CDPClient:
        if self._client and self._client.is_connected:
            return self._client

        # Attempt transparent re-attachment if the QA Bot browser process is still alive
        if self._session_info and is_process_running(self._session_info.pid):
            logger.info(
                "CDP WebSocket disconnected; reconnecting to active browser (PID %d, port %d)",
                self._session_info.pid,
                self._session_info.port,
            )
            self._connect_to_first_page(self._session_info.port)
            if self._client and self._client.is_connected:
                return self._client

        raise CDPConnectionError("Not connected to any active browser page.")

    def check_health(self, timeout: float = 3.0) -> bool:
        """Verify that the active CDP connection and page JS context are responsive."""
        if not self.is_connected:
            self._session_healthy = False
            return False
        try:
            val = self._evaluate("1", timeout=timeout)
            self._session_healthy = val == 1
            return self._session_healthy
        except (CDPTimeoutError, CDPConnectionError, CDPProtocolError, BrowserError):
            self._session_healthy = False
            return False

    def recover_session(self, timeout: float = 5.0) -> bool:
        """Attempt bounded one-shot recovery after a page timeout or transient CDP failure."""
        if self._client is not None and self._client.is_connected:
            try:
                self._client.send_command("Page.stopLoading", timeout=min(timeout, 2.0))
            except Exception:
                pass
            if self.check_health(timeout=min(timeout, 3.0)):
                return True

        if self._session_info and is_process_running(self._session_info.pid):
            logger.info(
                "Attempting bounded CDP reconnection to active browser (PID %d, port %d)",
                self._session_info.pid,
                self._session_info.port,
            )
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None
            try:
                self._connect_to_first_page(self._session_info.port)
                if self.check_health(timeout=min(timeout, 3.0)):
                    return True
            except Exception as exc:
                logger.warning("Bounded CDP reconnection failed: %s", exc)

        self._session_healthy = False
        return False

    def _evaluate(
        self,
        expression: str,
        return_by_value: bool = True,
        timeout: Optional[float] = None,
        context_id: Optional[int] = None,
    ) -> Any:
        """Evaluate JavaScript in the active page or frame context via CDP Runtime.evaluate."""
        client = self._ensure_client()
        params: Dict[str, Any] = {
            "expression": expression,
            "returnByValue": return_by_value,
            "awaitPromise": True,
        }
        if context_id is not None:
            params["contextId"] = context_id
        result = client.send_command(
            "Runtime.evaluate",
            params,
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = details.get("text", "JavaScript evaluation error")
            exc_obj = details.get("exception", {})
            desc = exc_obj.get("description", text) if isinstance(exc_obj, dict) else text
            raise CDPProtocolError(f"Page evaluation failed: {desc}", method="Runtime.evaluate")

        remote_obj = result.get("result", {})
        return remote_obj.get("value")

    def list_frames(self) -> List[FrameInfo]:
        """List all frames in the current page via CDP Page.getFrameTree."""
        client = self._ensure_client()
        res = client.send_command("Page.getFrameTree")
        tree = res.get("frameTree") if isinstance(res, dict) else None
        if not isinstance(tree, dict):
            return []

        root_frame = tree.get("frame", {})
        main_origin = str(root_frame.get("securityOrigin") or "")
        frames: List[FrameInfo] = []

        def _walk(node: Dict[str, Any], is_root: bool = False) -> None:
            f = node.get("frame") or {}
            fid = str(f.get("id") or "")
            if fid:
                origin = str(f.get("securityOrigin") or "")
                cross_origin = bool(
                    not is_root
                    and main_origin
                    and origin
                    and origin != "://"
                    and origin != main_origin
                )
                frames.append(
                    FrameInfo(
                        frame_id=fid,
                        parent_frame_id=f.get("parentId"),
                        name=str(f.get("name") or ""),
                        url=str(f.get("url") or ""),
                        security_origin=origin or None,
                        is_main_frame=is_root,
                        is_cross_origin=cross_origin,
                        accessible=not cross_origin,
                    )
                )
            for child in node.get("childFrames") or []:
                if isinstance(child, dict):
                    _walk(child, is_root=False)

        _walk(tree, is_root=True)
        return frames

    def _get_frame_context_id(self, frame_id: str) -> int:
        """Resolve an isolated execution context ID for a same-origin accessible frame."""
        frames = self.list_frames()
        target_frame = next((f for f in frames if f.frame_id == frame_id), None)
        if target_frame is None:
            raise BrowserError(f"Frame '{frame_id}' was not found or has detached.")
        if target_frame.is_main_frame:
            # Main frame can evaluate directly without isolated world if needed,
            # or use createIsolatedWorld. Using createIsolatedWorld keeps it uniform.
            pass
        if target_frame.is_cross_origin or not target_frame.accessible:
            raise BrowserError(
                f"Frame '{frame_id}' is cross-origin ({target_frame.security_origin}) "
                "and blocked by cross-origin isolation."
            )

        client = self._ensure_client()
        try:
            res = client.send_command(
                "Page.createIsolatedWorld",
                {"frameId": frame_id, "worldName": "qa_bot_frame"},
            )
        except (CDPProtocolError, CDPTimeoutError, CDPConnectionError) as exc:
            raise BrowserError(f"Failed to access frame '{frame_id}': {exc}") from exc

        ctx_id = res.get("executionContextId") if isinstance(res, dict) else None
        if not isinstance(ctx_id, int):
            raise BrowserError(f"No executionContextId returned for frame '{frame_id}'.")
        return ctx_id

    def _evaluate_in_frame(
        self,
        expression: str,
        frame_id: Optional[str] = None,
        return_by_value: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Evaluate JS either in the main page or in a specific accessible frame."""
        if not frame_id:
            return self._evaluate(expression, return_by_value=return_by_value, timeout=timeout)
        ctx_id = self._get_frame_context_id(frame_id)
        return self._evaluate(
            expression,
            return_by_value=return_by_value,
            timeout=timeout,
            context_id=ctx_id,
        )

    def _get_frame_viewport_offset(self, frame_id: Optional[str]) -> Tuple[float, float]:
        """Compute viewport (x, y) offset of a child frame relative to the main document."""
        if not frame_id:
            return 0.0, 0.0
        frames = self.list_frames()
        frame_map = {f.frame_id: f for f in frames}
        cur = frame_map.get(frame_id)
        if not cur or cur.is_main_frame:
            return 0.0, 0.0

        client = self._ensure_client()
        offset_x = 0.0
        offset_y = 0.0
        visited = set()
        while cur and not cur.is_main_frame and cur.frame_id not in visited:
            visited.add(cur.frame_id)
            try:
                owner = client.send_command("DOM.getFrameOwner", {"frameId": cur.frame_id})
                backend_id = owner.get("backendNodeId") if isinstance(owner, dict) else None
                if backend_id:
                    resolved = client.send_command("DOM.resolveNode", {"backendNodeId": backend_id})
                    obj = resolved.get("object", {}) if isinstance(resolved, dict) else {}
                    obj_id = obj.get("objectId")
                    if obj_id:
                        rect_res = client.send_command(
                            "Runtime.callFunctionOn",
                            {
                                "objectId": obj_id,
                                "functionDeclaration": "function() { const r = this.getBoundingClientRect(); return { x: r.left, y: r.top }; }",
                                "returnByValue": True,
                            },
                        )
                        val = rect_res.get("result", {}).get("value", {}) if isinstance(rect_res, dict) else {}
                        offset_x += float(val.get("x") or 0.0)
                        offset_y += float(val.get("y") or 0.0)
            except Exception:
                pass
            cur = frame_map.get(cur.parent_frame_id) if cur.parent_frame_id else None
        return offset_x, offset_y

    def inspect_frame(self, frame_id: str, max_elements: int = 80) -> DOMSnapshot:
        """Capture a structured DOM snapshot inside a specific accessible frame."""
        script = f"""(() => {{
            {_JS_ELEMENT_SERIALIZER}
            const candidates = Array.from(document.querySelectorAll(
                'a, button, input, select, textarea, [role], [onclick], h1, h2, h3, label'
            ));
            const elements = [];
            for (const el of candidates) {{
                const info = __qaInspectElement(el);
                if (info && info.visible) {{
                    info.frame_id = {json.dumps(frame_id)};
                    elements.push(info);
                }}
                if (elements.length >= {int(max_elements)}) break;
            }}
            const bodyText = document.body ? (document.body.innerText || '').trim().replace(/\\s+/g, ' ') : '';
            return {{
                url: window.location.href,
                title: document.title || '',
                ready_state: document.readyState || '',
                text_preview: bodyText.slice(0, 500),
                elements: elements
            }};
        }})()"""
        raw = self._evaluate_in_frame(script, frame_id=frame_id)
        return DOMSnapshot.model_validate(raw)

    def navigate_frame(self, frame_id: str, url: str) -> ActionResult:
        """Navigate a specific frame to a new URL."""
        lowered = url.strip().lower()
        if lowered.startswith(("javascript:", "vbscript:")):
            return ActionResult(
                action="navigate_frame",
                verification_status=VerificationStatus.FAILED,
                verification_notes="Blocked unsafe script URL scheme for frame navigation.",
                error_message=f"Unsafe URL scheme: {url}",
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        frames = self.list_frames()
        target_frame = next((f for f in frames if f.frame_id == frame_id), None)
        if target_frame is None:
            return ActionResult(
                action="navigate_frame",
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Frame '{frame_id}' not found or detached.",
                error_message=f"Frame '{frame_id}' not found.",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )

        client = self._ensure_client()
        try:
            nav_res = client.send_command("Page.navigate", {"url": url, "frameId": frame_id})
        except (CDPTimeoutError, CDPProtocolError, CDPConnectionError) as exc:
            return ActionResult(
                action="navigate_frame",
                dispatched=True,
                executed=False,
                before_url=target_frame.url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Frame navigation command failed.",
                error_message=str(exc),
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        if isinstance(nav_res, dict) and "errorText" in nav_res:
            return ActionResult(
                action="navigate_frame",
                dispatched=True,
                executed=False,
                before_url=target_frame.url,
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Frame navigation error: {nav_res['errorText']}",
                error_message=str(nav_res["errorText"]),
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        time.sleep(0.25)
        updated_frames = self.list_frames()
        updated = next((f for f in updated_frames if f.frame_id == frame_id), None)
        after_url = updated.url if updated else url
        return ActionResult(
            action="navigate_frame",
            dispatched=True,
            executed=True,
            before_url=target_frame.url,
            after_url=after_url,
            verification_status=VerificationStatus.VERIFIED,
            verification_notes=f"Navigated frame '{frame_id}' to {after_url}.",
            data={"frame_id": frame_id, "url": after_url},
        )

    def configure_downloads(
        self,
        download_dir: Optional[Path] = None,
        behavior: str = "allow",
    ) -> Path:
        """Configure CDP browser download behavior restricted to the run's downloads directory."""
        allowed_root = self.paths.base_dir.resolve()
        default_dir = self.paths.get_run_downloads_dir(self.run_id, create=True).resolve()
        target_dir = (download_dir.resolve() if download_dir is not None else default_dir)

        try:
            target_dir.relative_to(allowed_root)
        except ValueError as exc:
            raise BrowserError(
                f"Download directory '{target_dir}' is outside allowed workspace '{allowed_root}'."
            ) from exc

        target_dir.mkdir(parents=True, exist_ok=True)
        self._download_dir = target_dir

        client = self._ensure_client()
        client.send_command(
            "Browser.setDownloadBehavior",
            {
                "behavior": behavior,
                "downloadPath": str(target_dir),
                "eventsEnabled": True,
            },
        )
        return target_dir

    def _sync_downloads_to_reporter(self) -> None:
        """Attach current download metadata to the active ExecutionReporter if available."""
        if not self.reporter:
            return
        record = getattr(self.reporter, "record", None)
        if record is not None and hasattr(record, "model_extra") and isinstance(record.model_extra, dict):
            record.model_extra["downloads"] = [d.model_dump() for d in self._downloads.values()]

    def _deduplicate_filename(self, suggested_name: str, current_guid: str) -> str:
        """Ensure a safe filename without path traversal or duplicate collisions."""
        safe_name = Path(suggested_name or "download.bin").name or "download.bin"
        existing_names = {
            d.final_filename or d.suggested_filename
            for g, d in self._downloads.items()
            if g != current_guid
        }
        if safe_name not in existing_names:
            return safe_name

        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix
        idx = 1
        while f"{stem} ({idx}){suffix}" in existing_names:
            idx += 1
        return f"{stem} ({idx}){suffix}"

    def _on_download_will_begin(self, _method: str, params: Dict[str, Any]) -> None:
        """Handle CDP Page.downloadWillBegin event."""
        guid = str(params.get("guid") or "")
        if not guid:
            return
        url = str(params.get("url") or "")
        raw_name = str(params.get("suggestedFilename") or "download.bin")
        safe_name = Path(raw_name).name or "download.bin"
        deduped = self._deduplicate_filename(safe_name, guid)
        self._downloads[guid] = DownloadRecord(
            guid=guid,
            url=url,
            suggested_filename=safe_name,
            final_filename=deduped,
            status="in_progress",
        )
        self._sync_downloads_to_reporter()

    def _on_download_progress(self, _method: str, params: Dict[str, Any]) -> None:
        """Handle CDP Page.downloadProgress event."""
        guid = str(params.get("guid") or "")
        if not guid:
            return
        rec = self._downloads.get(guid)
        if rec is None:
            rec = DownloadRecord(guid=guid, suggested_filename="download.bin", final_filename="download.bin")
            self._downloads[guid] = rec

        state = str(params.get("state") or "inProgress")
        rec.total_bytes = int(params.get("totalBytes") or rec.total_bytes or 0)
        rec.received_bytes = int(params.get("receivedBytes") or rec.received_bytes or 0)

        if state == "completed":
            rec.status = "completed"
            dl_dir = self._download_dir or self.paths.get_run_downloads_dir(self.run_id, create=False)
            raw_path = params.get("filePath")
            if raw_path:
                candidate = Path(str(raw_path)).resolve()
                try:
                    candidate.relative_to(dl_dir.resolve())
                    rec.file_path = str(candidate)
                    rec.final_filename = candidate.name
                except ValueError:
                    rec.file_path = str(dl_dir / (rec.final_filename or rec.suggested_filename))
            else:
                rec.file_path = str(dl_dir / (rec.final_filename or rec.suggested_filename))
        elif state == "canceled":
            rec.status = "canceled"
            rec.error_message = "Download was canceled."
        elif state == "interrupted":
            rec.status = "failed"
            rec.error_message = str(params.get("errorMessage") or "Download was interrupted.")
        else:
            rec.status = "in_progress"

        self._sync_downloads_to_reporter()

    def list_downloads(self) -> List[DownloadRecord]:
        """Return all observed downloads in the current browser session."""
        return list(self._downloads.values())

    def wait_for_download(self, timeout: float = 15.0, guid: Optional[str] = None) -> Optional[DownloadRecord]:
        """Wait for a download to reach a terminal state (completed, canceled, or failed)."""
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            candidates = (
                [self._downloads[guid]] if guid and guid in self._downloads else list(self._downloads.values())
            )
            for rec in candidates:
                if rec.status in ("completed", "canceled", "failed"):
                    return rec
            time.sleep(0.1)
        if guid and guid in self._downloads:
            return self._downloads[guid]
        return list(self._downloads.values())[-1] if self._downloads else None

    def _get_page_state(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Observe current URL, title, readyState, and lightweight DOM signature."""
        state = self._evaluate(
            """(() => {
                const html = document.documentElement ? document.documentElement.innerHTML : '';
                let hash = 2166136261;
                for (let i = 0; i < html.length; i++) {
                    hash ^= html.charCodeAt(i);
                    hash = Math.imul(hash, 16777619);
                }
                return {
                    url: window.location.href,
                    title: document.title || '',
                    readyState: document.readyState || '',
                    htmlLength: html.length,
                    domHash: hash >>> 0,
                    activeTag: document.activeElement ? document.activeElement.tagName.toLowerCase() : '',
                    scrollX: window.scrollX || 0,
                    scrollY: window.scrollY || 0
                };
            })()""",
            timeout=timeout,
        )
        return state if isinstance(state, dict) else {}

    def _try_get_page_state(self, timeout: float = 3.0) -> Dict[str, Any]:
        """Best-effort page state read that never raises on a busy or timed-out page."""
        try:
            return self._get_page_state(timeout=timeout)
        except (CDPTimeoutError, CDPConnectionError, CDPProtocolError, BrowserError):
            return {"url": self._last_url} if self._last_url else {}

    def navigate(self, url: str, timeout: Optional[float] = None) -> ActionResult:
        """Navigate to a URL and verify page load completion."""
        if not self.reporter:
            return self._navigate_impl(url, timeout=timeout)

        step_id = self.reporter.next_step_id()
        t0 = time.monotonic()
        self.reporter.emit_event(
            EventType.PAGE_NAVIGATION_STARTED,
            f"Navigating to {url}",
            step_id=step_id,
            payload={"url": url},
            terminal_tag="NAVIGATION",
        )
        self.reporter.emit_event(EventType.STEP_STARTED, f"Navigate: {url}", step_id=step_id)

        res = self._navigate_impl(url, timeout=timeout)
        shots: List[str] = []
        if res.verification_status == VerificationStatus.VERIFIED:
            title = res.data.get("title") or res.after_url or url
            self.reporter.emit_event(
                EventType.PAGE_LOADED,
                f"Loaded: {title}",
                step_id=step_id,
                payload={"url": res.after_url, "title": res.data.get("title", "")},
                terminal_tag="PAGE",
            )
            nav_shot = self._try_auto_screenshot("navigation", step_id=step_id)
            if nav_shot:
                shots.append(nav_shot)
        elif self.is_session_healthy:
            err_shot = self._try_auto_screenshot(f"navigation_{res.verification_status.value}", step_id=step_id)
            if err_shot:
                shots.append(err_shot)

        self._record_action_outcome(step_id, "navigate", url, res, t0, shots)
        return res

    def _navigate_impl(self, url: str, timeout: Optional[float] = None) -> ActionResult:
        """Internal navigation execution."""
        if not _is_valid_navigation_url(url):
            return ActionResult(
                action="navigate",
                dispatched=False,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Invalid navigation URL: '{url}'",
                error_message=f"URL '{url}' is not a valid http, https, file, or about:blank URL.",
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        try:
            client = self._ensure_client()
        except (CDPConnectionError, BrowserError) as exc:
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=False,
                executed=False,
                before_url=self._last_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Browser session is not connected.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )

        effective_timeout = timeout or float(self.config.navigation_timeout_seconds or self.config.default_timeout_seconds)
        before_state = self._try_get_page_state(timeout=min(effective_timeout, 3.0))
        before_url = before_state.get("url") or self._last_url

        client.clear_events()
        try:
            nav_res = client.send_command("Page.navigate", {"url": url}, timeout=effective_timeout)
        except CDPTimeoutError as exc:
            # Best-effort stop so the renderer does not remain stuck on the slow page
            try:
                client.send_command("Page.stopLoading", timeout=2.0)
            except Exception:
                pass
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Navigation command timed out.",
                error_message=str(exc),
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )
        except CDPConnectionError as exc:
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP connection lost during navigation.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )
        except CDPProtocolError as exc:
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Navigation command failed.",
                error_message=str(exc),
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        if "errorText" in nav_res:
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Browser navigation error: {nav_res['errorText']}",
                error_message=nav_res["errorText"],
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        # Wait for Page.loadEventFired or document.readyState == 'complete'
        try:
            client.wait_for_event("Page.loadEventFired", timeout=min(effective_timeout, 15.0))
        except CDPTimeoutError:
            # Poll readyState as fallback for fast local pages or cached loads
            deadline = time.monotonic() + min(effective_timeout, 5.0)
            while time.monotonic() < deadline:
                state = self._try_get_page_state(timeout=min(effective_timeout, 2.0))
                if state.get("readyState") == "complete":
                    break
                time.sleep(0.15)
        except CDPConnectionError as exc:
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP connection lost while waiting for page load.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )

        try:
            after_state = self._get_page_state(timeout=min(effective_timeout, 5.0))
        except CDPTimeoutError as exc:
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Timed out inspecting page state after navigation.",
                error_message=str(exc),
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )
        except (CDPConnectionError, CDPProtocolError, BrowserError) as exc:
            self._session_healthy = False
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                before_url=before_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Failed to inspect page state after navigation.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )

        self._session_healthy = True
        after_url = after_state.get("url", "")
        ready_state = after_state.get("readyState", "")

        if after_url.startswith("chrome-error://"):
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=True,
                before_url=before_url,
                after_url=after_url,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Browser landed on an error page.",
                error_message=f"Navigation to '{url}' resulted in browser error page ({after_url}).",
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )

        if ready_state in ("complete", "interactive") and after_url:
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=True,
                before_url=before_url,
                after_url=after_url,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Page loaded (readyState={ready_state}, title='{after_state.get('title', '')}').",
                data={"title": after_state.get("title", ""), "ready_state": ready_state},
            )

        return ActionResult(
            action="navigate",
            dispatched=True,
            executed=True,
            before_url=before_url,
            after_url=after_url,
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes=f"Navigation dispatched, but readyState='{ready_state}'.",
            data={"title": after_state.get("title", ""), "ready_state": ready_state},
        )

    def get_dom_snapshot(self, max_elements: int = 80) -> DOMSnapshot:
        """Capture a structured DOM snapshot of the active page."""
        script = f"""(() => {{
            {_JS_ELEMENT_SERIALIZER}
            const candidates = Array.from(document.querySelectorAll(
                'nav a, nav button, [role="navigation"] a, [role="navigation"] button, ' +
                '[role="menuitem"], [role="tab"], [data-href], [data-to], [to], ' +
                'a, button, input, select, textarea, [role], [onclick], h1, h2, h3'
            ));
            const seen = new Set();
            const elements = [];
            for (const el of candidates) {{
                if (seen.has(el)) continue;
                seen.add(el);
                const info = __qaInspectElement(el);
                if (info && info.visible) {{
                    elements.push(info);
                }}
                if (elements.length >= {int(max_elements)}) break;
            }}
            const bodyText = document.body ? (document.body.innerText || '').trim().replace(/\\s+/g, ' ') : '';
            return {{
                url: window.location.href,
                title: document.title || '',
                ready_state: document.readyState || '',
                text_preview: bodyText.slice(0, 500),
                elements: elements
            }};
        }})()"""
        raw = self._evaluate(script)
        return DOMSnapshot.model_validate(raw)

    def discover_navigation_items(self, base_url: Optional[str] = None) -> List[NavigationItem]:
        """Dynamically discover visible navigation items using DOM semantics and attributes."""
        snapshot = self.get_dom_snapshot(max_elements=120)
        base_host = (urlparse(base_url or snapshot.url).hostname or "").lower()
        items: List[NavigationItem] = []
        seen_keys: set[tuple[str, str]] = set()

        for el in snapshot.elements:
            if not el.is_navigation or not el.visible or not el.enabled:
                continue
            label = (el.accessible_name or el.text or el.attributes.get("aria-label") or el.attributes.get("title") or "").strip()
            if not label and not el.nav_destination:
                continue
            dest = el.nav_destination
            is_ext = False
            if dest:
                parsed_dest = urlparse(dest)
                dest_host = (parsed_dest.hostname or "").lower()
                if parsed_dest.scheme in ("http", "https") and base_host and dest_host and dest_host != base_host:
                    is_ext = True
            key = (label.lower(), dest or el.selector or "")
            if key in seen_keys:
                continue
            seen_keys.add(key)
            items.append(
                NavigationItem(
                    label=label or (dest or ""),
                    role=el.role,
                    tag=el.tag,
                    selector=el.selector,
                    destination=dest,
                    in_nav_container=True,
                    is_external=is_ext,
                    visible=el.visible,
                    enabled=el.enabled,
                )
            )
        return items

    def find_elements(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        include_hidden: bool = True,
        frame_id: Optional[str] = None,
    ) -> List[ElementInfo]:
        """Locate DOM elements matching CSS selector, visible text, role, and/or attributes."""
        criteria_json = json.dumps({
            "selector": selector,
            "text": text,
            "role": role.lower() if role else None,
            "attributes": attributes or {},
            "include_hidden": include_hidden,
        })
        script = f"""(() => {{
            {_JS_ELEMENT_SERIALIZER}
            const criteria = {criteria_json};
            let pool = [];
            if (criteria.selector) {{
                try {{
                    pool = Array.from(document.querySelectorAll(criteria.selector));
                }} catch (e) {{
                    return {{ error: 'Invalid CSS selector: ' + e.message }};
                }}
            }} else {{
                pool = Array.from(document.querySelectorAll('*'));
            }}

            const matchedNodes = [];
            for (const el of pool) {{
                const info = __qaInspectElement(el);
                if (!info) continue;
                if (!criteria.include_hidden && !info.visible) continue;

                if (criteria.role && (info.role || '').toLowerCase() !== criteria.role) {{
                    continue;
                }}

                if (criteria.text) {{
                    const needle = criteria.text.toLowerCase().trim();
                    const cleanNeedle = needle.replace(/[\\s*:]+$/g, '').trim();
                    const compactNeedle = cleanNeedle.replace(/[\\s_-]+/g, '');
                    const hay = (info.text || '').toLowerCase();
                    const accName = (info.accessible_name || '').toLowerCase();
                    const titleAttr = (info.attributes.title || '').toLowerCase();
                    const placeholder = (info.attributes.placeholder || '').toLowerCase();
                    const ariaLabel = (info.attributes['aria-label'] || '').toLowerCase();
                    const nameAttr = (info.attributes.name || '').toLowerCase();
                    const idAttr = (info.attributes.id || '').toLowerCase();
                    const fields = [hay, accName, titleAttr, placeholder, ariaLabel, nameAttr, idAttr];
                    const matchedText = fields.some(f => f && (
                        f.includes(needle) ||
                        (cleanNeedle && f.includes(cleanNeedle)) ||
                        (compactNeedle && compactNeedle.length >= 3 && f.replace(/[\\s_-]+/g, '').includes(compactNeedle))
                    ));
                    if (!matchedText) {{
                        continue;
                    }}
                }}

                let attrMatch = true;
                for (const [k, v] of Object.entries(criteria.attributes)) {{
                    if (info.attributes[k] !== String(v)) {{
                        attrMatch = false;
                        break;
                    }}
                }}
                if (!attrMatch) continue;

                matchedNodes.push({{ el: el, info: info }});
            }}

            // When searching by text without an explicit CSS selector, exclude ancestor containers
            // whose descendants also matched the same text (e.g., html, body, form).
            let finalNodes = matchedNodes;
            if (criteria.text && !criteria.selector && matchedNodes.length > 1) {{
                finalNodes = matchedNodes.filter(item =>
                    !matchedNodes.some(other => other.el !== item.el && item.el.contains(other.el))
                );
            }}

            const results = finalNodes.slice(0, 50).map(item => item.info);
            return {{ elements: results }};
        }})()"""
        raw = self._evaluate_in_frame(script, frame_id=frame_id)
        if isinstance(raw, dict) and "error" in raw:
            raise BrowserError(raw["error"])
        raw_elements = raw.get("elements", []) if isinstance(raw, dict) else []
        elements = []
        for item in raw_elements:
            if isinstance(item, dict) and frame_id:
                item["frame_id"] = frame_id
            elements.append(ElementInfo.model_validate(item))
        return elements

    def _resolve_single_element(
        self,
        action_name: str,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        frame_id: Optional[str] = None,
    ) -> Tuple[Optional[ElementInfo], Optional[ActionResult]]:
        """Resolve a target element safely, rejecting missing or ambiguous targets."""
        if not any([selector, text, role, attributes]):
            return None, ActionResult(
                action=action_name,
                verification_status=VerificationStatus.FAILED,
                verification_notes="No target selector, text, role, or attributes provided.",
                error_message="Target specification is required.",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )

        matches: List[ElementInfo] = []
        last_browser_err: Optional[BrowserError] = None
        try:
            matches = self.find_elements(
                selector=selector,
                text=text,
                role=role,
                attributes=attributes,
                include_hidden=True,
                frame_id=frame_id,
            )
        except BrowserError as exc:
            last_browser_err = exc

        # If a structural/stale CSS selector failed or matched nothing, fall back to semantic locators
        if not matches and selector and any([text, role, attributes]):
            try:
                matches = self.find_elements(
                    selector=None,
                    text=text,
                    role=role,
                    attributes=attributes,
                    include_hidden=True,
                    frame_id=frame_id,
                )
                last_browser_err = None
            except BrowserError as exc:
                last_browser_err = exc

        if last_browser_err is not None and not matches:
            return None, ActionResult(
                action=action_name,
                verification_status=VerificationStatus.FAILED,
                verification_notes=str(last_browser_err),
                error_message=str(last_browser_err),
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )

        if not matches:
            return None, ActionResult(
                action=action_name,
                verification_status=VerificationStatus.FAILED,
                verification_notes="No matching element found in DOM.",
                error_message=f"Element not found (selector={selector}, text={text}, role={role}).",
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )

        if len(matches) == 1:
            return matches[0], None

        # Disambiguate: prefer visible elements, and if text given, exact text match
        visible_matches = [m for m in matches if m.visible]
        if len(visible_matches) == 1:
            return visible_matches[0], None

        if text and visible_matches:
            exact = [m for m in visible_matches if m.text.strip().lower() == text.strip().lower()]
            if len(exact) == 1:
                return exact[0], None

        return None, ActionResult(
            action=action_name,
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes=f"Ambiguous target: matched {len(matches)} elements ({len(visible_matches)} visible).",
            error_message=f"Target matched {len(matches)} elements; refine selector, text, or role.",
            failure_category=FailureCategory.TARGET_NOT_FOUND,
        )

    def _scroll_element_into_view_and_refresh(self, element: ElementInfo) -> ElementInfo:
        """Scroll target element into viewport center and return updated ElementInfo."""
        if not element.selector:
            return element
        sel_json = json.dumps(element.selector)
        script = f"""(() => {{
            {_JS_ELEMENT_SERIALIZER}
            const el = document.querySelector({sel_json});
            if (!el) return null;
            el.scrollIntoView({{ block: 'center', inline: 'center', behavior: 'instant' }});
            return __qaInspectElement(el);
        }})()"""
        raw = self._evaluate_in_frame(script, frame_id=element.frame_id)
        if isinstance(raw, dict):
            if element.frame_id:
                raw["frame_id"] = element.frame_id
            return ElementInfo.model_validate(raw)
        return element

    def click(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        frame_id: Optional[str] = None,
    ) -> ActionResult:
        """Click a visible, enabled element and verify observable browser state changes."""
        target_desc = text or selector or role or "element"
        return self._run_reported_action(
            "click",
            target_desc,
            lambda: self._click_impl(
                selector=selector, text=text, role=role, attributes=attributes, frame_id=frame_id
            ),
            capture_before_after=True,
        )

    def _click_impl(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        frame_id: Optional[str] = None,
    ) -> ActionResult:
        target, err_res = self._resolve_single_element(
            "click",
            selector=selector,
            text=text,
            role=role,
            attributes=attributes,
            frame_id=frame_id,
        )
        if err_res or not target:
            return err_res  # type: ignore[return-value]

        if not target.visible:
            return ActionResult(
                action="click",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target element is not visible; refusing to click.",
                error_message=f"Element '{target.selector}' is hidden.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        if not target.enabled:
            return ActionResult(
                action="click",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target element is disabled; refusing to click.",
                error_message=f"Element '{target.selector}' is disabled.",
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        target = self._scroll_element_into_view_and_refresh(target)
        if not target.bounding_box or target.bounding_box.width <= 0 or target.bounding_box.height <= 0:
            return ActionResult(
                action="click",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Element has zero-sized bounding box after scroll.",
                error_message="Cannot click element with empty bounding box.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        before_state = self._get_page_state()
        before_frame_sig = None
        if target.frame_id:
            try:
                before_frame_sig = self._evaluate_in_frame(
                    "document.documentElement ? document.documentElement.innerHTML.length + ':' + (document.activeElement ? document.activeElement.tagName : '') : ''",
                    frame_id=target.frame_id,
                )
            except Exception:
                before_frame_sig = None
        off_x, off_y = self._get_frame_viewport_offset(target.frame_id)
        cx = target.bounding_box.center_x + off_x
        cy = target.bounding_box.center_y + off_y
        client = self._ensure_client()

        try:
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy},
            )
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
        except (CDPTimeoutError, CDPProtocolError, CDPConnectionError) as exc:
            return ActionResult(
                action="click",
                dispatched=True,
                executed=False,
                element=target,
                before_url=before_state.get("url"),
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP mouse event dispatch failed.",
                error_message=str(exc),
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        time.sleep(0.25)
        after_state = self._get_page_state()
        url_changed = after_state.get("url") != before_state.get("url")
        dom_changed = (
            after_state.get("htmlLength") != before_state.get("htmlLength")
            or after_state.get("domHash") != before_state.get("domHash")
        )
        focus_changed = after_state.get("activeTag") != before_state.get("activeTag")

        # Wait briefly for async page loads or delayed SPA route transitions if not yet settled
        if (url_changed and after_state.get("readyState") == "loading") or (
            not url_changed and not dom_changed and not focus_changed and not target.frame_id
        ):
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                time.sleep(0.15)
                polled = self._try_get_page_state(timeout=1.5)
                if not polled:
                    break
                after_state = polled
                url_changed = after_state.get("url") != before_state.get("url")
                dom_changed = (
                    after_state.get("htmlLength") != before_state.get("htmlLength")
                    or after_state.get("domHash") != before_state.get("domHash")
                )
                focus_changed = after_state.get("activeTag") != before_state.get("activeTag")
                if url_changed and after_state.get("readyState") in ("complete", "interactive"):
                    break
                if dom_changed:
                    break
        frame_changed = False
        if target.frame_id and before_frame_sig is not None:
            try:
                after_frame_sig = self._evaluate_in_frame(
                    "document.documentElement ? document.documentElement.innerHTML.length + ':' + (document.activeElement ? document.activeElement.tagName : '') : ''",
                    frame_id=target.frame_id,
                )
                frame_changed = after_frame_sig != before_frame_sig
            except Exception:
                frame_changed = False

        if url_changed or dom_changed or focus_changed or frame_changed:
            reasons = []
            if url_changed:
                reasons.append(f"URL changed to {after_state.get('url')}")
            if dom_changed or frame_changed:
                reasons.append("DOM updated")
            if focus_changed:
                reasons.append(f"active element changed to <{after_state.get('activeTag')}>")
            return ActionResult(
                action="click",
                dispatched=True,
                executed=True,
                element=target,
                before_url=before_state.get("url"),
                after_url=after_state.get("url"),
                verification_status=VerificationStatus.VERIFIED,
                verification_notes="Click executed and verified: " + ", ".join(reasons) + ".",
            )

        return ActionResult(
            action="click",
            dispatched=True,
            executed=True,
            element=target,
            before_url=before_state.get("url"),
            after_url=after_state.get("url"),
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes=(
                "Click dispatched at element center, but no URL, DOM, or focus change was observed."
            ),
        )

    def type_text(
        self,
        input_text: str,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        clear_first: bool = True,
        frame_id: Optional[str] = None,
    ) -> ActionResult:
        """Focus an editable element, enter text via CDP, and verify the element value."""
        elem_desc = selector or text or role or "input"
        safe_desc = f"{elem_desc} ({redact_typed_input(input_text, elem_desc)})"
        return self._run_reported_action(
            "type",
            safe_desc,
            lambda: self._type_text_impl(
                input_text=input_text,
                selector=selector,
                text=text,
                role=role,
                attributes=attributes,
                clear_first=clear_first,
                frame_id=frame_id,
            ),
            capture_before_after=True,
        )

    def _type_text_impl(
        self,
        input_text: str,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
        clear_first: bool = True,
        frame_id: Optional[str] = None,
    ) -> ActionResult:
        target, err_res = self._resolve_single_element(
            "type",
            selector=selector,
            text=text,
            role=role,
            attributes=attributes,
            frame_id=frame_id,
        )
        if err_res or not target:
            return err_res  # type: ignore[return-value]

        if not target.visible:
            return ActionResult(
                action="type",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target input element is not visible.",
                error_message=f"Element '{target.selector}' is hidden.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        if not target.enabled or not target.editable:
            return ActionResult(
                action="type",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target element is disabled or not editable.",
                error_message=f"Element '{target.selector}' cannot accept text input.",
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        target = self._scroll_element_into_view_and_refresh(target)
        if not target.bounding_box:
            return ActionResult(
                action="type",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Element has no bounding box.",
                error_message="Cannot focus element without bounding box.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        before_state = self._get_page_state()
        client = self._ensure_client()
        off_x, off_y = self._get_frame_viewport_offset(target.frame_id)
        cx = target.bounding_box.center_x + off_x
        cy = target.bounding_box.center_y + off_y

        try:
            # Click to focus
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )

            if clear_first and target.selector:
                sel_json = json.dumps(target.selector)
                self._evaluate_in_frame(
                    f"""(() => {{
                        const el = document.querySelector({sel_json});
                        if (el) {{
                            el.focus();
                            if ('value' in el) el.value = '';
                            else if (el.isContentEditable) el.innerText = '';
                            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        }}
                    }})()""",
                    frame_id=target.frame_id,
                )

            if input_text:
                client.send_command("Input.insertText", {"text": input_text})
        except (CDPTimeoutError, CDPProtocolError, CDPConnectionError) as exc:
            return ActionResult(
                action="type",
                dispatched=True,
                executed=False,
                element=target,
                before_url=before_state.get("url"),
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP text input failed.",
                error_message=str(exc),
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        # Verify read-back value (fall back to activeElement if selector was dynamic)
        observed_val = None
        sel_json = json.dumps(target.selector) if target.selector else "null"
        observed_val = self._evaluate_in_frame(
            f"""(() => {{
                const sel = {sel_json};
                const el = (sel ? document.querySelector(sel) : null) || document.activeElement;
                if (!el) return null;
                return ('value' in el) ? el.value : (el.innerText || '');
            }})()""",
            frame_id=target.frame_id,
        )

        after_state = self._get_page_state()
        if observed_val is not None and (
            observed_val == input_text or (not clear_first and str(observed_val).endswith(input_text))
        ):
            return ActionResult(
                action="type",
                dispatched=True,
                executed=True,
                element=target,
                before_url=before_state.get("url"),
                after_url=after_state.get("url"),
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Typed text verified in element (length={len(str(observed_val))}).",
                data={"observed_value": observed_val},
            )

        return ActionResult(
            action="type",
            dispatched=True,
            executed=True,
            element=target,
            before_url=before_state.get("url"),
            after_url=after_state.get("url"),
            verification_status=VerificationStatus.FAILED,
            verification_notes=f"Expected value '{input_text}', but observed '{observed_val}'.",
            error_message="Typed text verification mismatch.",
            failure_category=FailureCategory.VERIFICATION_FAILURE,
            data={"observed_value": observed_val},
        )

    def press_key(self, key_combo: str) -> ActionResult:
        """Send keyboard input (e.g. 'Enter', 'Tab', 'Escape', 'Ctrl+A')."""
        return self._run_reported_action(
            "key",
            key_combo,
            lambda: self._press_key_impl(key_combo),
            capture_before_after=False,
        )

    def _press_key_impl(self, key_combo: str) -> ActionResult:
        parts = [p.strip() for p in key_combo.split("+") if p.strip()]
        if not parts:
            return ActionResult(
                action="key",
                verification_status=VerificationStatus.FAILED,
                verification_notes="Empty key specification.",
                error_message="Key name cannot be empty.",
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        modifiers_mask = 0
        for mod in parts[:-1]:
            bit = _MODIFIER_BITS.get(mod.lower())
            if bit is None:
                return ActionResult(
                    action="key",
                    verification_status=VerificationStatus.FAILED,
                    verification_notes=f"Unsupported modifier key '{mod}'.",
                    error_message=f"Unknown modifier key '{mod}'.",
                    failure_category=FailureCategory.CLICK_INPUT_FAILED,
                )
            modifiers_mask |= bit

        main_key = parts[-1]
        lower_key = main_key.lower()
        if lower_key in _SPECIAL_KEYS:
            cdp_key, cdp_code, vk = _SPECIAL_KEYS[lower_key]
        elif len(main_key) == 1:
            cdp_key = main_key
            cdp_code = f"Key{main_key.upper()}" if main_key.isalpha() else main_key
            vk = ord(main_key.upper())
        else:
            return ActionResult(
                action="key",
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Unsupported key '{main_key}'.",
                error_message=f"Unsupported key '{main_key}'.",
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        before_state = self._get_page_state()
        client = self._ensure_client()

        try:
            client.send_command(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyDown",
                    "key": cdp_key,
                    "code": cdp_code,
                    "windowsVirtualKeyCode": vk,
                    "modifiers": modifiers_mask,
                },
            )
            client.send_command(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyUp",
                    "key": cdp_key,
                    "code": cdp_code,
                    "windowsVirtualKeyCode": vk,
                    "modifiers": modifiers_mask,
                },
            )
        except (CDPTimeoutError, CDPProtocolError, CDPConnectionError) as exc:
            return ActionResult(
                action="key",
                dispatched=True,
                executed=False,
                before_url=before_state.get("url"),
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP keyboard dispatch failed.",
                error_message=str(exc),
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        time.sleep(0.2)
        after_state = self._get_page_state()
        if (
            after_state.get("url") != before_state.get("url")
            or after_state.get("htmlLength") != before_state.get("htmlLength")
            or after_state.get("domHash") != before_state.get("domHash")
            or after_state.get("activeTag") != before_state.get("activeTag")
        ):
            return ActionResult(
                action="key",
                dispatched=True,
                executed=True,
                before_url=before_state.get("url"),
                after_url=after_state.get("url"),
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Key '{key_combo}' executed and page state changed.",
            )

        return ActionResult(
            action="key",
            dispatched=True,
            executed=True,
            before_url=before_state.get("url"),
            after_url=after_state.get("url"),
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes=f"Key '{key_combo}' dispatched, but no URL, DOM, or focus change was observed.",
        )

    def hover(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
    ) -> ActionResult:
        """Move pointer over a visible element and verify hover state."""
        target_desc = text or selector or role or "element"
        return self._run_reported_action(
            "hover",
            target_desc,
            lambda: self._hover_impl(selector=selector, text=text, role=role, attributes=attributes),
            capture_before_after=False,
        )

    def _hover_impl(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        role: Optional[str] = None,
        attributes: Optional[Dict[str, str]] = None,
    ) -> ActionResult:
        target, err_res = self._resolve_single_element(
            "hover", selector=selector, text=text, role=role, attributes=attributes
        )
        if err_res or not target:
            return err_res  # type: ignore[return-value]

        if not target.visible:
            return ActionResult(
                action="hover",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target element is not visible.",
                error_message=f"Element '{target.selector}' is hidden.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        target = self._scroll_element_into_view_and_refresh(target)
        if not target.bounding_box:
            return ActionResult(
                action="hover",
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Target element has no bounding box.",
                error_message="Cannot hover element without bounding box.",
                failure_category=FailureCategory.TARGET_NOT_VISIBLE,
            )

        before_state = self._get_page_state()
        before_hover_meta: Dict[str, Any] = {}
        if target.selector:
            sel_json = json.dumps(target.selector)
            raw_meta = self._evaluate(
                f"""(() => {{
                    const el = document.querySelector({sel_json});
                    if (!el) return {{}};
                    const s = window.getComputedStyle(el);
                    return {{
                        bg: s.backgroundColor,
                        color: s.color,
                        opacity: s.opacity,
                        transform: s.transform,
                        attrs: Array.from(el.attributes).map(a => a.name + '=' + a.value).join(';')
                    }};
                }})()"""
            )
            if isinstance(raw_meta, dict):
                before_hover_meta = raw_meta

        client = self._ensure_client()
        cx = target.bounding_box.center_x
        cy = target.bounding_box.center_y

        try:
            # Ensure tab is active so Chromium processes :hover in headed mode
            try:
                client.send_command("Page.bringToFront")
            except Exception:
                pass
            # Move slightly off-center first if possible so mouseenter fires reliably
            if cx > 2 and cy > 2:
                client.send_command(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": cx - 2, "y": cy - 2, "pointerType": "mouse"},
                )
            client.send_command(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy, "pointerType": "mouse"},
            )
        except (CDPTimeoutError, CDPProtocolError, CDPConnectionError) as exc:
            return ActionResult(
                action="hover",
                dispatched=True,
                executed=False,
                element=target,
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP mouseMoved failed.",
                error_message=str(exc),
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        # Poll briefly for browser to apply :hover / mouseenter / style or DOM changes
        is_hovered = False
        style_changed = False
        attr_changed = False
        dom_changed = False
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if target.selector:
                sel_json = json.dumps(target.selector)
                after_hover_meta = self._evaluate(
                    f"""(() => {{
                        const el = document.querySelector({sel_json});
                        if (!el) return {{}};
                        const s = window.getComputedStyle(el);
                        return {{
                            hovered: el.matches(':hover'),
                            bg: s.backgroundColor,
                            color: s.color,
                            opacity: s.opacity,
                            transform: s.transform,
                            attrs: Array.from(el.attributes).map(a => a.name + '=' + a.value).join(';')
                        }};
                    }})()"""
                )
                if isinstance(after_hover_meta, dict):
                    is_hovered = bool(after_hover_meta.get("hovered"))
                    style_changed = any(
                        after_hover_meta.get(k) != before_hover_meta.get(k)
                        for k in ("bg", "color", "opacity", "transform")
                        if k in before_hover_meta
                    )
                    attr_changed = (
                        "attrs" in before_hover_meta
                        and after_hover_meta.get("attrs") != before_hover_meta.get("attrs")
                    )

            after_state = self._get_page_state()
            dom_changed = (
                after_state.get("htmlLength") != before_state.get("htmlLength")
                or after_state.get("domHash") != before_state.get("domHash")
            )

            if is_hovered or style_changed or attr_changed or dom_changed:
                break
            time.sleep(0.05)

        if is_hovered or style_changed or attr_changed or dom_changed:
            reasons = []
            if is_hovered:
                reasons.append(":hover state active")
            if style_changed:
                reasons.append("computed style changed")
            if attr_changed:
                reasons.append("element attributes changed")
            if dom_changed:
                reasons.append("DOM updated")
            return ActionResult(
                action="hover",
                dispatched=True,
                executed=True,
                element=target,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes="Pointer moved over element and verified (" + ", ".join(reasons) + ").",
            )

        return ActionResult(
            action="hover",
            dispatched=True,
            executed=True,
            element=target,
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes="Pointer moved to element center, but no :hover, style, or DOM change was observed.",
        )

    def scroll(
        self,
        direction: str = "down",
        amount: int = 400,
        selector: Optional[str] = None,
    ) -> ActionResult:
        """Scroll the page or a target container/element and verify scroll offset change."""
        target_desc = f"{direction}" + (f" ({selector})" if selector else "")
        return self._run_reported_action(
            "scroll",
            target_desc,
            lambda: self._scroll_impl(direction=direction, amount=amount, selector=selector),
            capture_before_after=False,
        )

    def _scroll_impl(
        self,
        direction: str = "down",
        amount: int = 400,
        selector: Optional[str] = None,
    ) -> ActionResult:
        norm_dir = direction.strip().lower()
        if norm_dir not in ("up", "down", "left", "right", "top", "bottom", "into_view"):
            return ActionResult(
                action="scroll",
                verification_status=VerificationStatus.FAILED,
                verification_notes=f"Invalid scroll direction '{direction}'.",
                error_message="Supported directions: up, down, left, right, top, bottom, into_view.",
                failure_category=FailureCategory.CLICK_INPUT_FAILED,
            )

        if norm_dir == "into_view":
            if not selector:
                return ActionResult(
                    action="scroll",
                    verification_status=VerificationStatus.FAILED,
                    verification_notes="Selector required when direction='into_view'.",
                    error_message="Provide --selector when scrolling an element into view.",
                    failure_category=FailureCategory.TARGET_NOT_FOUND,
                )
            target, err_res = self._resolve_single_element("scroll", selector=selector)
            if err_res or not target:
                return err_res  # type: ignore[return-value]
            refreshed = self._scroll_element_into_view_and_refresh(target)
            return ActionResult(
                action="scroll",
                dispatched=True,
                executed=True,
                element=refreshed,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"Scrolled element '{selector}' into view.",
            )

        dx, dy = 0, 0
        if norm_dir == "down":
            dy = abs(amount)
        elif norm_dir == "up":
            dy = -abs(amount)
        elif norm_dir == "right":
            dx = abs(amount)
        elif norm_dir == "left":
            dx = -abs(amount)

        sel_json = json.dumps(selector) if selector else "null"
        script = f"""(() => {{
            const sel = {sel_json};
            const el = sel ? document.querySelector(sel) : null;
            if (sel && !el) {{
                return {{ error: 'Scroll container not found: ' + sel }};
            }}
            const target = el || document.scrollingElement || document.documentElement;
            const beforeX = el ? el.scrollLeft : window.scrollX;
            const beforeY = el ? el.scrollTop : window.scrollY;
            if ('{norm_dir}' === 'top') {{
                target.scrollTo({{ top: 0, behavior: 'instant' }});
            }} else if ('{norm_dir}' === 'bottom') {{
                target.scrollTo({{ top: target.scrollHeight, behavior: 'instant' }});
            }} else {{
                if (el) el.scrollBy({dx}, {dy});
                else window.scrollBy({dx}, {dy});
            }}
            const afterX = el ? el.scrollLeft : window.scrollX;
            const afterY = el ? el.scrollTop : window.scrollY;
            return {{ beforeX, beforeY, afterX, afterY }};
        }})()"""

        res = self._evaluate(script)
        if isinstance(res, dict) and "error" in res:
            return ActionResult(
                action="scroll",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes=res["error"],
                error_message=res["error"],
                failure_category=FailureCategory.TARGET_NOT_FOUND,
            )

        changed = (res.get("afterX") != res.get("beforeX")) or (res.get("afterY") != res.get("beforeY"))
        if changed:
            return ActionResult(
                action="scroll",
                dispatched=True,
                executed=True,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=(
                    f"Scrolled {norm_dir}: ({res.get('beforeX')}, {res.get('beforeY')}) -> "
                    f"({res.get('afterX')}, {res.get('afterY')})."
                ),
                data=res,
            )

        return ActionResult(
            action="scroll",
            dispatched=True,
            executed=True,
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes=(
                f"Scroll {norm_dir} executed, but position remained at "
                f"({res.get('afterX')}, {res.get('afterY')}) (possibly at scroll boundary)."
            ),
            data=res,
        )

    def capture_screenshot(
        self,
        label: str = "screenshot",
        full_page: bool = False,
        step_id: Optional[str] = None,
    ) -> ActionResult:
        """Capture a viewport or full-page PNG screenshot and save it in the local run directory."""
        client = self._ensure_client()
        self._step_counter += 1
        effective_step_id = step_id or f"step_{self._step_counter:03d}"

        screenshots_dir = self.paths.get_run_screenshots_dir(self.run_id, create=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        short_id = uuid.uuid4().hex[:6]
        safe_label = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in label) or "screenshot"
        file_path = screenshots_dir / f"{effective_step_id}_{safe_label}_{timestamp}_{short_id}.png"

        try:
            params: Dict[str, Any] = {"format": "png", "fromSurface": True}
            if full_page:
                params["captureBeyondViewport"] = True
            res = client.send_command("Page.captureScreenshot", params)
            b64_data = res.get("data")
            if not b64_data:
                raise CDPProtocolError("Page.captureScreenshot returned empty image data.")
            png_bytes = base64.b64decode(b64_data)
            file_path.write_bytes(png_bytes)
        except Exception as exc:
            return ActionResult(
                action="screenshot",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Screenshot capture failed.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )

        if not file_path.is_file() or file_path.stat().st_size == 0:
            return ActionResult(
                action="screenshot",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Screenshot file was not written or is empty.",
                error_message=f"Empty or missing screenshot file at {file_path}.",
                failure_category=FailureCategory.VERIFICATION_FAILURE,
            )

        byte_size = file_path.stat().st_size
        if self.reporter:
            self.reporter.register_screenshot(
                file_path=file_path,
                label=safe_label,
                full_page=full_page,
                byte_size=byte_size,
                step_id=effective_step_id,
                page_url=self._last_url,
            )

        shot_result = ScreenshotResult(
            file_path=str(file_path),
            full_page=full_page,
            run_id=self.run_id,
            step_id=effective_step_id,
            byte_size=byte_size,
        )
        evidence = EvidenceReference(
            evidence_type="screenshot",
            file_path=str(file_path),
            description=f"{'Full-page' if full_page else 'Viewport'} screenshot ({byte_size} bytes)",
            metadata={"full_page": full_page, "step_id": effective_step_id},
        )
        return ActionResult(
            action="screenshot",
            dispatched=True,
            executed=True,
            verification_status=VerificationStatus.VERIFIED,
            verification_notes=f"Saved screenshot to {file_path} ({byte_size} bytes).",
            evidence=[evidence],
            data=shot_result.model_dump(),
        )

    def handle_javascript_dialog(self, accept: bool = False, prompt_text: Optional[str] = None) -> ActionResult:
        """Dismiss or accept an active browser JavaScript alert/confirm/prompt dialog via CDP."""
        try:
            client = self._ensure_client()
            params: Dict[str, Any] = {"accept": bool(accept)}
            if prompt_text is not None:
                params["promptText"] = prompt_text
            client.send_command("Page.handleJavaScriptDialog", params, timeout=5.0)
            return ActionResult(
                action="handle_dialog",
                dispatched=True,
                executed=True,
                verification_status=VerificationStatus.VERIFIED,
                verification_notes=f"JavaScript dialog {'accepted' if accept else 'dismissed'}.",
            )
        except Exception as exc:
            return ActionResult(
                action="handle_dialog",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Failed to handle JavaScript dialog.",
                error_message=str(exc),
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )

    def close(
        self,
        keep_open: bool = False,
        run_status: Optional[RunStatus] = None,
        error_summary: Optional[str] = None,
    ) -> None:
        """Close the CDP connection and optionally shut down the QA Bot browser process."""
        if keep_open:
            if self._client is not None:
                self._client.close()
                self._client = None
            if self.reporter:
                self.reporter.save_run_record()
            logger.info("Leaving browser open (PID %s)", self._session_info.pid if self._session_info else "unknown")
            return

        try:
            if (self.reporter and self.is_session_healthy and self.auto_screenshots
                    and run_status not in (RunStatus.CANCELLED, RunStatus.FAILED)):
                self._try_auto_screenshot("final_state")

            if self._client is not None:
                if self._client.is_connected and self._session_healthy:
                    try:
                        self._client.send_command("Browser.close", timeout=3.0)
                    except Exception:
                        pass
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None
        finally:
            try:
                self._process_manager.terminate()
            except Exception as exc:
                logger.warning("Browser process cleanup failed: %s", exc)
                if self.reporter:
                    self.reporter.record_warning(f"Browser cleanup failed: {sanitize_text(str(exc))}")
            finally:
                self._session_info = None
                self._session_healthy = False
                if self.reporter:
                    final_status = run_status or RunStatus.COMPLETED
                    self.reporter.finalize(
                        status=final_status,
                        final_url=self._last_url,
                        error_summary=error_summary,
                    )

    def __enter__(self) -> "BrowserEngine":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if exc_type is KeyboardInterrupt:
            self.close(keep_open=False, run_status=RunStatus.INTERRUPTED, error_summary="Interrupted by user.")
        elif exc_type is not None:
            self.close(keep_open=False, run_status=RunStatus.FAILED, error_summary=str(exc_val))
        else:
            self.close(keep_open=False)

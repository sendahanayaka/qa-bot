"""Bounded BFS website discovery and candidate element extraction via BrowserEngine."""

from collections import deque
import re
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import BrowserError, CDPConnectionError, CDPTimeoutError
from qa_bot.config.settings import ScanConfig
from qa_bot.core.status import EventType, FailureCategory, VerificationStatus
from qa_bot.reporting.sanitizer import is_sensitive_key, sanitize_text
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.models import (
    CandidateElement,
    CrawlScope,
    DiscoveredLink,
    DiscoveredPage,
    ScanStopReason,
)
from qa_bot.scan.url_utils import is_same_origin, normalize_url, validate_crawl_target

_CONSEQUENTIAL_FORM_RE = re.compile(
    r"\b(login|log\s*in|sign\s*in|sign\s*up|register|checkout|pay|payment|"
    r"purchase|buy|order|delete|remove|destroy|publish|send|transfer|submit)\b",
    re.IGNORECASE,
)

_COOKIE_CONSENT_RE = re.compile(
    r"\b(cookie|cookies|cookie\s*(consent|banner|policy|settings|preferences|notice)|"
    r"accept\s*(all\s*)?cookies|reject\s*(all\s*)?cookies|decline\s*(all\s*)?cookies|"
    r"manage\s*cookies|consent\s*(settings|preferences)|gdpr|onetrust|cookiebot)\b",
    re.IGNORECASE,
)

_LOW_PRIORITY_POLICY_RE = re.compile(
    r"(cookie|cookies|privacy|terms|legal|gdpr|ccpa|disclaimer|imprint|opt[-_\s]?out|consent)",
    re.IGNORECASE,
)

_JS_EXTRACT_PAGE = r"""(() => {
    function buildSelector(node) {
        if (!node || node.nodeType !== 1) return '';
        if (node.id) return '#' + CSS.escape(node.id);
        const parts = [];
        let cur = node;
        while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'html') {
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
            cur = cur.parentElement;
        }
        return parts.join(' > ');
    }

    function isVisible(el) {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return (
            style.display !== 'none' &&
            style.visibility !== 'hidden' &&
            parseFloat(style.opacity || '1') > 0 &&
            rect.width > 0 &&
            rect.height > 0
        );
    }

    const canonicalEl = document.querySelector('link[rel="canonical"]');
    const canonicalUrl = canonicalEl ? (canonicalEl.getAttribute('href') || '').trim() : null;

    const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
        .filter(isVisible)
        .map(h => (h.innerText || h.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 200))
        .filter(Boolean)
        .slice(0, 30);

    const links = Array.from(document.querySelectorAll('a[href]'))
        .slice(0, 200)
        .map(a => ({
            href: (a.getAttribute('href') || '').trim(),
            label: (a.innerText || a.textContent || a.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 120),
            selector: buildSelector(a),
            visible: isVisible(a),
            in_primary_nav: Boolean(a.closest('nav, header, [role="navigation"], [role="banner"]')),
            in_footer_or_banner: Boolean(a.closest('footer, [role="contentinfo"], [id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'))
        }));

    const candidates = [];
    const controls = Array.from(document.querySelectorAll(
        'a[href], button, input, select, textarea, form, [role="tab"], [role="button"]'
    )).slice(0, 120);

    for (const el of controls) {
        const tag = el.tagName.toLowerCase();
        const typeAttr = (el.getAttribute('type') || '').toLowerCase();
        const roleAttr = (el.getAttribute('role') || '').toLowerCase();
        let elType = 'other';
        if (tag === 'form') elType = 'form';
        else if (tag === 'a') elType = 'link';
        else if (tag === 'button' || roleAttr === 'button') elType = 'button';
        else if (tag === 'select') elType = 'select';
        else if (roleAttr === 'tab') elType = 'tab';
        else if (tag === 'input' && typeAttr === 'search') elType = 'search';
        else if (tag === 'input' && typeAttr === 'checkbox') elType = 'checkbox';
        else if (tag === 'input' || tag === 'textarea') elType = 'input';

        const ariaLabel = el.getAttribute('aria-label') || '';
        const placeholder = el.getAttribute('placeholder') || '';
        const nameAttr = el.getAttribute('name') || '';
        const label = (
            el.innerText || el.textContent || ariaLabel || placeholder || nameAttr || ''
        ).trim().replace(/\s+/g, ' ').slice(0, 120);

        const hasPassword = tag === 'form'
            ? Boolean(el.querySelector('input[type="password"]'))
            : (tag === 'input' && typeAttr === 'password');
        const inCookieBanner = Boolean(
            el.closest('[id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i], [aria-label*="cookie" i], [aria-label*="consent" i]')
        );

        candidates.push({
            element_type: elType,
            label: label,
            accessible_name: (ariaLabel || placeholder || nameAttr || null),
            selector: buildSelector(el),
            target_url: tag === 'a' ? (el.getAttribute('href') || '').trim() : null,
            form_method: tag === 'form' ? (el.getAttribute('method') || 'GET').toUpperCase() : null,
            form_action: tag === 'form' ? (el.getAttribute('action') || '').trim() : null,
            visible: isVisible(el),
            enabled: !el.disabled && el.getAttribute('aria-disabled') !== 'true',
            has_password: hasPassword,
            in_cookie_banner: inCookieBanner,
            input_type: typeAttr
        });
    }

    return {
        url: window.location.href,
        title: document.title || '',
        canonical_url: canonicalUrl,
        headings: headings,
        links: links,
        candidates: candidates
    };
})()"""


def _classify_candidate_safety(raw_cand: Dict[str, Any]) -> str:
    if raw_cand.get("has_password"):
        return "sensitive"
    combined = " ".join(
        str(raw_cand.get(k) or "")
        for k in ("label", "accessible_name", "form_action", "selector", "input_type", "target_url")
    )
    if raw_cand.get("in_cookie_banner") or _COOKIE_CONSENT_RE.search(combined):
        return "cookie_consent"
    if is_sensitive_key(combined):
        return "sensitive"
    el_type = raw_cand.get("element_type", "")
    if el_type == "form" and _CONSEQUENTIAL_FORM_RE.search(combined):
        return "consequential"
    if el_type == "button" and _CONSEQUENTIAL_FORM_RE.search(combined):
        return "consequential"
    return "safe_read_only"


def _link_discovery_priority(raw_link: Dict[str, Any], norm_link: str) -> int:
    """Assign lower score (higher priority) to primary nav and user-facing links over policy/cookie links."""
    label = str(raw_link.get("label") or "")
    if _LOW_PRIORITY_POLICY_RE.search(norm_link) or _LOW_PRIORITY_POLICY_RE.search(label):
        return 3
    if raw_link.get("in_footer_or_banner"):
        return 2
    if raw_link.get("in_primary_nav"):
        return 0
    return 1


class WebsiteScanner:
    """Bounded, scope-enforced website discovery engine built on BrowserEngine."""

    def __init__(
        self,
        engine: BrowserEngine,
        reporter: RunReporter,
        scan_config: ScanConfig,
        allowed_domains: Optional[List[str]] = None,
        allow_local: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.engine = engine
        self.reporter = reporter
        self.config = scan_config
        self.allowed_domains = allowed_domains or []
        self.allow_local = allow_local
        self.cancel_event = cancel_event or threading.Event()

    def discover(
        self,
        start_url: str,
        scope: CrawlScope = CrawlScope.SAME_ORIGIN,
    ) -> Tuple[List[DiscoveredPage], List[DiscoveredLink], ScanStopReason, int]:
        """Run bounded BFS discovery from start_url.

        Returns:
            (discovered_pages, out_of_scope_links, stop_reason, max_depth_reached)
        """
        norm_start = normalize_url(start_url)
        if not norm_start:
            return [], [], ScanStopReason.FATAL_ERROR, 0

        ok, reason = validate_crawl_target(
            norm_start,
            start_url=norm_start,
            scope=scope,
            allowed_domains=self.allowed_domains,
            allow_local=self.allow_local,
        )
        if not ok:
            self.reporter.record_warning(f"Starting URL blocked by safety policy: {reason}")
            return [], [], ScanStopReason.FATAL_ERROR, 0

        queue: Deque[Tuple[str, int]] = deque([(norm_start, 0)])
        queued_urls: Set[str] = {norm_start}
        visited_urls: Set[str] = set()
        discovered_pages: List[DiscoveredPage] = []
        out_of_scope_links: List[DiscoveredLink] = []
        seen_oos: Set[str] = set()
        max_depth_reached = 0
        saw_depth_limit = False

        started_monotonic = time.monotonic()
        stop_reason = ScanStopReason.COMPLETED_DISCOVERY

        while queue:
            if self.cancel_event.is_set():
                stop_reason = ScanStopReason.USER_CANCELLED
                break

            if (time.monotonic() - started_monotonic) >= self.config.timeout_seconds:
                stop_reason = ScanStopReason.TIME_LIMIT_REACHED
                self.reporter.record_warning(
                    f"Scan time limit ({self.config.timeout_seconds}s) reached; stopping discovery."
                )
                break

            if len(discovered_pages) >= self.config.max_pages:
                stop_reason = ScanStopReason.MAX_PAGES_REACHED
                break

            current_url, depth = queue.popleft()
            if current_url in visited_urls:
                continue

            if len(discovered_pages) > 0 and self.config.request_pacing_ms > 0:
                if self.cancel_event.wait(self.config.request_pacing_ms / 1000.0):
                    stop_reason = ScanStopReason.USER_CANCELLED
                    break

            max_depth_reached = max(max_depth_reached, depth)
            visited_urls.add(current_url)

            self.reporter.emit_event(
                EventType.LOG_EMITTED,
                f"Discovering page ({len(discovered_pages) + 1}/{self.config.max_pages}, depth={depth}): {current_url}",
                terminal_tag="SCAN",
            )

            remaining_s = self.config.timeout_seconds - (time.monotonic() - started_monotonic)
            if remaining_s <= 0:
                stop_reason = ScanStopReason.TIME_LIMIT_REACHED
                self.reporter.record_warning(
                    f"Scan time limit ({self.config.timeout_seconds}s) reached; stopping discovery."
                )
                break

            nav_timeout = min(float(self.config.navigation_timeout_seconds), max(1.0, remaining_s))
            nav_res = self.engine.navigate(
                current_url,
                timeout=nav_timeout,
            )
            if self.cancel_event.is_set():
                stop_reason = ScanStopReason.USER_CANCELLED
                break
            if nav_res.verification_status == VerificationStatus.FAILED:
                err_msg = nav_res.error_message or nav_res.verification_notes
                discovered_pages.append(
                    DiscoveredPage(
                        url=current_url,
                        normalized_url=current_url,
                        depth=depth,
                        error=err_msg,
                        visited=False,
                    )
                )
                is_conn_or_timeout = (
                    nav_res.failure_category == FailureCategory.BROWSER_ENGINE_FAILURE
                    or "timed out" in (err_msg or "").lower()
                    or not getattr(self.engine, "is_connected", True)
                )
                if is_conn_or_timeout:
                    rec_timeout = min(5.0, max(1.0, self.config.timeout_seconds - (time.monotonic() - started_monotonic)))
                    if not self.engine.recover_session(timeout=rec_timeout):
                        self.reporter.record_warning(
                            f"Unrecoverable browser/CDP failure while scanning '{current_url}': {err_msg}"
                        )
                        stop_reason = ScanStopReason.FATAL_ERROR
                        break
                    self.reporter.record_recovery(
                        f"Recovered browser session after navigation failure on '{current_url}'; continuing scan."
                    )
                continue

            final_url = nav_res.after_url or current_url
            norm_final = normalize_url(final_url) or current_url

            # Post-redirect scope validation
            redir_ok, redir_reason = validate_crawl_target(
                norm_final,
                start_url=norm_start,
                scope=scope,
                allowed_domains=self.allowed_domains,
                allow_local=self.allow_local,
            )
            if not redir_ok:
                self.reporter.record_warning(f"Redirect blocked during discovery: {redir_reason}")
                discovered_pages.append(
                    DiscoveredPage(
                        url=final_url,
                        normalized_url=norm_final,
                        depth=depth,
                        error=redir_reason,
                        visited=False,
                    )
                )
                continue

            visited_urls.add(norm_final)

            # Extract DOM structure, links, and candidate controls
            eval_timeout = min(
                float(self.config.navigation_timeout_seconds),
                max(1.0, self.config.timeout_seconds - (time.monotonic() - started_monotonic)),
            )
            try:
                try:
                    raw_page = self.engine._evaluate(_JS_EXTRACT_PAGE, timeout=eval_timeout)
                except TypeError:
                    raw_page = self.engine._evaluate(_JS_EXTRACT_PAGE)
                if not isinstance(raw_page, dict):
                    raw_page = {}
            except Exception as exc:
                discovered_pages.append(
                    DiscoveredPage(
                        url=final_url,
                        normalized_url=norm_final,
                        depth=depth,
                        error=f"DOM inspection failed: {exc}",
                        visited=True,
                    )
                )
                if isinstance(exc, (CDPTimeoutError, CDPConnectionError, BrowserError)) or not getattr(
                    self.engine, "is_connected", True
                ):
                    rec_timeout = min(
                        5.0, max(1.0, self.config.timeout_seconds - (time.monotonic() - started_monotonic))
                    )
                    if not self.engine.recover_session(timeout=rec_timeout):
                        self.reporter.record_warning(
                            f"Unrecoverable browser/CDP failure during DOM inspection on '{norm_final}': {exc}"
                        )
                        stop_reason = ScanStopReason.FATAL_ERROR
                        break
                    self.reporter.record_recovery(
                        f"Recovered browser session after DOM inspection error on '{norm_final}'; continuing scan."
                    )
                continue

            title = sanitize_text(str(raw_page.get("title") or ""))
            canonical_raw = raw_page.get("canonical_url")
            canonical_norm = normalize_url(canonical_raw, base_url=final_url) if canonical_raw else None
            if canonical_norm:
                visited_urls.add(canonical_norm)

            headings = [sanitize_text(str(h)) for h in raw_page.get("headings", [])]

            # Process links
            page_links: List[DiscoveredLink] = []
            seen_page_links: Set[str] = set()
            next_depth_links: List[Tuple[int, int, str]] = []
            for link_idx, raw_link in enumerate(raw_page.get("links", [])):
                href = str(raw_link.get("href") or "")
                norm_link = normalize_url(href, base_url=final_url)
                if not norm_link or norm_link in seen_page_links:
                    continue
                seen_page_links.add(norm_link)

                label = sanitize_text(str(raw_link.get("label") or ""))
                internal = is_same_origin(norm_link, norm_start)
                in_scope, _ = validate_crawl_target(
                    norm_link,
                    start_url=norm_start,
                    scope=scope,
                    allowed_domains=self.allowed_domains,
                    allow_local=self.allow_local,
                )

                link_obj = DiscoveredLink(
                    url=norm_link,
                    normalized_url=norm_link,
                    label=label,
                    is_internal=internal,
                    in_scope=in_scope,
                    source_page=norm_final,
                    selector=raw_link.get("selector"),
                )
                page_links.append(link_obj)

                if in_scope:
                    if norm_link not in visited_urls and norm_link not in queued_urls:
                        if depth + 1 <= self.config.max_depth:
                            prio = _link_discovery_priority(raw_link, norm_link)
                            next_depth_links.append((prio, link_idx, norm_link))
                        else:
                            saw_depth_limit = True
                else:
                    if norm_link not in seen_oos:
                        seen_oos.add(norm_link)
                        out_of_scope_links.append(link_obj)

            for _, _, norm_link in sorted(next_depth_links, key=lambda item: (item[0], item[1])):
                if norm_link not in queued_urls:
                    queue.append((norm_link, depth + 1))
                    queued_urls.add(norm_link)

            # Process candidate interactive elements (deduplicated per page)
            candidates: List[CandidateElement] = []
            seen_candidates: Set[Tuple[str, ...]] = set()
            for raw_cand in raw_page.get("candidates", []):
                cand_type = str(raw_cand.get("element_type") or "other")
                cand_label = sanitize_text(str(raw_cand.get("label") or ""))
                acc_name = sanitize_text(str(raw_cand.get("accessible_name") or "")) or None
                form_action = sanitize_text(str(raw_cand.get("form_action") or "")) or None
                target_raw = raw_cand.get("target_url")
                target_norm = normalize_url(target_raw, base_url=final_url) if target_raw else None
                cand_sel = raw_cand.get("selector")
                safety_cls = _classify_candidate_safety(raw_cand)

                if cand_type == "link" and target_norm:
                    dedupe_key: Tuple[str, ...] = ("link", target_norm)
                elif cand_label or acc_name:
                    dedupe_key = (
                        cand_type,
                        (cand_label or acc_name or "").lower(),
                        (form_action or "").lower(),
                    )
                else:
                    dedupe_key = (cand_type, str(cand_sel or ""))

                if dedupe_key in seen_candidates:
                    continue
                seen_candidates.add(dedupe_key)

                candidates.append(
                    CandidateElement(
                        page_url=norm_final,
                        element_type=cand_type,
                        label=cand_label,
                        accessible_name=acc_name,
                        selector=cand_sel,
                        target_url=target_norm,
                        form_method=raw_cand.get("form_method"),
                        form_action=form_action,
                        visible=bool(raw_cand.get("visible", True)),
                        enabled=bool(raw_cand.get("enabled", True)),
                        safety_classification=safety_cls,
                    )
                )

            shot_path: Optional[str] = None
            if self.engine.reporter and self.engine.reporter.record.screenshots:
                # Navigation already captured a screenshot in BrowserEngine.navigate(); reuse latest
                shot_path = self.engine.reporter.record.screenshots[-1].file_path

            page_obj = DiscoveredPage(
                url=final_url,
                normalized_url=norm_final,
                canonical_url=canonical_norm,
                title=title,
                depth=depth,
                headings=headings,
                links=page_links,
                candidate_elements=candidates,
                screenshot_path=shot_path,
                visited=True,
            )
            discovered_pages.append(page_obj)

            self.reporter.emit_event(
                EventType.PAGE_DISCOVERED,
                f"Discovered page '{title or norm_final}' ({len(page_links)} links, {len(candidates)} candidates)",
                payload={
                    "url": norm_final,
                    "depth": depth,
                    "links_count": len(page_links),
                    "candidates_count": len(candidates),
                },
                terminal_tag="DISCOVERY",
            )

        if stop_reason == ScanStopReason.COMPLETED_DISCOVERY:
            if len(discovered_pages) >= self.config.max_pages and queue:
                stop_reason = ScanStopReason.MAX_PAGES_REACHED
            elif saw_depth_limit and not queue:
                stop_reason = ScanStopReason.MAX_DEPTH_REACHED

        return discovered_pages, out_of_scope_links, stop_reason, max_depth_reached

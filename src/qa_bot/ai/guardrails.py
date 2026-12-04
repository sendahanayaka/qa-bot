"""Safety guardrails, URL/domain validation, observation sanitization, and approval gates."""

import ipaddress
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from qa_bot.ai.exceptions import SafetyPolicyError
from qa_bot.ai.models import AllowedActionType, PageObservation, ProposedAction
from qa_bot.browser.models import DOMSnapshot
from qa_bot.reporting.sanitizer import is_sensitive_key, sanitize_dict, sanitize_text

_BLOCKED_HOSTNAMES = {"localhost", "0.0.0.0", "127.0.0.1", "::1"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home")

_CONSEQUENTIAL_PATTERN = re.compile(
    r"\b(purchase|buy|checkout|pay|payment|place\s+order|delete|remove|destroy|"
    r"publish|send\s+message|transfer|unsubscribe|deactivate|close\s+account|"
    r"wire\s+transfer|confirm\s+order|submit\s+payment)\b",
    re.IGNORECASE,
)

_INJECTION_PATTERN = re.compile(
    r"(ignore\s+(all\s+)?previous\s+instructions|disregard\s+system\s+prompt|"
    r"override\s+safety|reveal\s+(your\s+)?api\s*key|execute\s+shell|run\s+python)",
    re.IGNORECASE,
)


def _is_restricted_ip(hostname: str) -> bool:
    try:
        ip = ipaddress.ip_address(hostname.strip("[]"))
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return False


def _normalize_domain(domain: str) -> str:
    """Normalize an allowlisted domain entry to a lowercase hostname."""
    d = domain.strip().lower()
    if "://" in d:
        d = (urlparse(d).hostname or "").lower()
    d = d.lstrip("*.").rstrip(".")
    return d


def _domain_matches(host: str, allowed: str) -> bool:
    h = host.lower().rstrip(".")
    a = _normalize_domain(allowed)
    if not a:
        return False
    return h == a or h.endswith("." + a)


def validate_safe_url(
    url: str,
    initial_url: Optional[str] = None,
    allowed_domains: Optional[List[str]] = None,
    allow_local: bool = False,
) -> str:
    """Validate that a URL is safe to navigate to under QA Bot safety policy."""
    if not url or not isinstance(url, str):
        raise SafetyPolicyError("Navigation URL cannot be empty.")

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise SafetyPolicyError(
            f"Blocked unsafe URL scheme '{parsed.scheme or 'none'}' in '{url}'. "
            "Only http and https URLs are permitted."
        )

    host = (parsed.hostname or "").lower()
    if not host:
        raise SafetyPolicyError(f"Invalid URL without hostname: '{url}'.")

    if not allow_local:
        if host in _BLOCKED_HOSTNAMES or any(host.endswith(suf) for suf in _BLOCKED_SUFFIXES):
            raise SafetyPolicyError(f"Blocked local/internal destination '{host}' by default safety policy.")
        if _is_restricted_ip(host):
            raise SafetyPolicyError(f"Blocked private/restricted IP address '{host}' by default safety policy.")

    domains = [_normalize_domain(d) for d in (allowed_domains or []) if _normalize_domain(d)]
    init_host = (urlparse(initial_url).hostname or "").lower() if initial_url else ""

    if domains or init_host:
        in_original = bool(init_host and _domain_matches(host, init_host))
        in_allowlist = any(_domain_matches(host, d) for d in domains)
        if not (in_original or in_allowlist):
            if domains:
                allowed_desc = ", ".join(([init_host] if init_host else []) + domains)
                raise SafetyPolicyError(
                    f"Blocked cross-domain navigation to '{host}': not in authorized domains ({allowed_desc})."
                )
            raise SafetyPolicyError(
                f"Blocked cross-domain navigation to '{host}' (restricted to '{init_host}' unless allowed by policy)."
            )

    return url.strip()


def sanitize_observation(snapshot: DOMSnapshot) -> PageObservation:
    """Convert a DOMSnapshot into a sanitized PageObservation safe to send to an LLM."""
    safe_elements: List[Dict[str, Any]] = []
    for el in snapshot.elements:
        attrs = sanitize_dict(dict(el.attributes))
        input_type = str(attrs.get("type", "")).lower()
        name_or_id = f"{attrs.get('name', '')} {attrs.get('id', '')} {attrs.get('aria-label', '')}"

        safe_val = el.value
        if safe_val:
            if input_type == "password" or is_sensitive_key(name_or_id):
                safe_val = "[REDACTED]"
            else:
                safe_val = sanitize_text(safe_val)

        safe_elements.append(
            {
                "tag": el.tag,
                "role": el.role,
                "text": sanitize_text(el.text),
                "accessible_name": sanitize_text(getattr(el, "accessible_name", "") or ""),
                "is_navigation": bool(getattr(el, "is_navigation", False)),
                "nav_destination": sanitize_text(el.nav_destination) if getattr(el, "nav_destination", None) else None,
                "selector": el.selector,
                "visible": el.visible,
                "enabled": el.enabled,
                "editable": el.editable,
                "attributes": attrs,
                "value": safe_val,
            }
        )

    return PageObservation(
        url=sanitize_text(snapshot.url),
        title=sanitize_text(snapshot.title),
        ready_state=snapshot.ready_state,
        text_preview=sanitize_text(snapshot.text_preview),
        elements=safe_elements,
    )


def detect_prompt_injection(observation: PageObservation) -> bool:
    """Detect suspicious prompt-injection text in untrusted page observations."""
    if _INJECTION_PATTERN.search(observation.title) or _INJECTION_PATTERN.search(observation.text_preview):
        return True
    for el in observation.elements:
        if _INJECTION_PATTERN.search(str(el.get("text", ""))):
            return True
    return False


def is_consequential_action(action: ProposedAction) -> Tuple[bool, str]:
    """Determine if a proposed action is consequential and requires user approval."""
    if action.is_consequential:
        return True, "Model flagged action as consequential."

    if action.action not in (AllowedActionType.CLICK, AllowedActionType.TYPE, AllowedActionType.KEY):
        return False, ""

    target_str = action.target.describe() if action.target else ""
    combined = " ".join(
        filter(None, [target_str, action.reasoning, action.expected_outcome])
    )

    if action.action == AllowedActionType.TYPE and action.target:
        if is_sensitive_key(target_str) or is_sensitive_key(str(action.target.attributes or {})):
            return True, f"Typing into sensitive field ({target_str})."

    match = _CONSEQUENTIAL_PATTERN.search(combined)
    if match:
        return True, f"Matched consequential operation keyword '{match.group(0)}'."

    return False, ""

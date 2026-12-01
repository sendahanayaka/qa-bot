"""Sensitive information sanitization for logs, events, JSON, and HTML reports."""

import re
from typing import Any, Dict, List

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "auth_header",
    "bearer",
    "cookie",
    "credential",
    "private_key",
    "client_secret",
    "session_key",
)

# Regex patterns for credential-like values embedded in strings or URLs
_SENSITIVE_VALUE_PATTERNS = [
    # Authorization headers
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(Basic\s+)[A-Za-z0-9+/]+=*"), r"\1[REDACTED]"),
    # API keys / tokens (OpenRouter, OpenAI, GitHub, GitLab, Slack, etc.)
    (re.compile(r"\bsk-or-v1-[A-Za-z0-9]{10,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bglpat-[A-Za-z0-9\-_]{16,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_TOKEN]"),
    # Query parameters or key=value pairs in strings/URLs
    (
        re.compile(r"(?i)([?&;,\s]|^)(password|passwd|pwd|token|access_token|api_key|apikey|secret|client_secret)=([^&\s;]+)"),
        r"\1\2=[REDACTED]",
    ),
]


def is_sensitive_key(key: str) -> bool:
    """Return True if a field name indicates sensitive or credential data."""
    lowered = key.strip().lower()
    return any(sub in lowered for sub in _SENSITIVE_KEY_SUBSTRINGS)


def sanitize_text(text: str) -> str:
    """Redact credential-like patterns from a free-form string."""
    if not text:
        return text
    cleaned = text
    for pattern, replacement in _SENSITIVE_VALUE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def sanitize_value(value: Any, key_hint: str | None = None) -> Any:
    """Recursively sanitize dicts, lists, and strings."""
    if key_hint and is_sensitive_key(key_hint):
        if value is None or value == "":
            return value
        return REDACTED

    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return sanitize_dict(value)
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_value(item) for item in value]
    return value


def sanitize_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deep-sanitized copy of a dictionary."""
    sanitized: Dict[str, Any] = {}
    for k, v in data.items():
        key_str = str(k)
        sanitized[key_str] = sanitize_value(v, key_hint=key_str)
    return sanitized


def redact_typed_input(text: str, target: str | None = None) -> str:
    """Never persist raw typed text in step/event records by default."""
    length = len(text or "")
    if target and is_sensitive_key(target):
        return "[SENSITIVE INPUT REDACTED]"
    return f"[INPUT REDACTED ({length} chars)]"

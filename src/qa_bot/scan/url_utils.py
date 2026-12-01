"""URL normalization, deduplication, and crawl-scope safety validation."""

from typing import List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from qa_bot.ai.exceptions import SafetyPolicyError
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.scan.models import CrawlScope


def _effective_port(scheme: str, port: Optional[int]) -> Optional[int]:
    if port is not None:
        return port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def normalize_url(raw_url: str, base_url: Optional[str] = None) -> Optional[str]:
    """Resolve relative URLs, strip fragments, normalize trailing slashes, and sort query params.

    Returns None for non-HTTP(S) or invalid URLs (e.g., mailto:, javascript:, tel:, file://).
    """
    if not raw_url or not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith("#"):
        return None

    lowered = cleaned.lower()
    if lowered.startswith(("javascript:", "mailto:", "tel:", "data:", "file:", "chrome:", "about:")):
        return None

    resolved = urljoin(base_url, cleaned) if base_url else cleaned
    parsed = urlparse(resolved)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None

    host = parsed.hostname.lower().rstrip(".")
    port = parsed.port
    default_port = 80 if scheme == "http" else 443
    if port and port != default_port:
        netloc = f"{host}:{port}"
    else:
        netloc = host

    # Normalize path: empty -> "/", strip trailing slash for non-root paths
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    # Sort query parameters for canonical deduplication
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    query_pairs.sort(key=lambda kv: (kv[0], kv[1]))
    query = urlencode(query_pairs)

    return urlunparse((scheme, netloc, path, "", query, ""))


def is_same_origin(url: str, start_url: str) -> bool:
    """Return True if url matches start_url's exact origin (scheme, hostname, effective port)."""
    p_url = urlparse(url)
    p_start = urlparse(start_url)
    if p_url.scheme.lower() != p_start.scheme.lower():
        return False
    if (p_url.hostname or "").lower().rstrip(".") != (p_start.hostname or "").lower().rstrip("."):
        return False
    return _effective_port(p_url.scheme.lower(), p_url.port) == _effective_port(
        p_start.scheme.lower(), p_start.port
    )


def validate_crawl_target(
    url: str,
    start_url: str,
    scope: CrawlScope = CrawlScope.SAME_ORIGIN,
    allowed_domains: Optional[List[str]] = None,
    allow_local: bool = False,
) -> Tuple[bool, str]:
    """Validate that a URL is safe and within the configured crawl scope."""
    try:
        validate_safe_url(
            url,
            initial_url=start_url,
            allowed_domains=allowed_domains if scope == CrawlScope.ALLOWLIST else None,
            allow_local=allow_local,
        )
    except SafetyPolicyError as exc:
        return False, str(exc)

    if scope == CrawlScope.SAME_ORIGIN and not is_same_origin(url, start_url):
        return False, f"Out of scope (not same-origin as {start_url}): {url}"

    return True, ""

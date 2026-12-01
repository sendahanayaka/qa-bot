"""Output formatting and validation helpers for QA Bot."""

from typing import Any, Dict
from urllib.parse import urlparse


def validate_url(url: str) -> bool:
    """Validate that a string is a well-formed HTTP or HTTPS URL."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def format_table(headers: list[str], rows: list[list[Any]]) -> str:
    """Render a clean text table suitable for terminal display without external dependencies."""
    if not rows:
        return "(empty)"

    str_rows = [[str(cell) for cell in row] for row in rows]
    col_widths = [len(h) for h in headers]
    for row in str_rows:
        for idx, cell in enumerate(row):
            if idx < len(col_widths):
                col_widths[idx] = max(col_widths[idx], len(cell))
            else:
                col_widths.append(len(cell))

    header_line = "  ".join(h.ljust(col_widths[i]) for i, h in enumerate(headers))
    separator_line = "  ".join("-" * col_widths[i] for i in range(len(headers)))
    data_lines = [
        "  ".join(cell.ljust(col_widths[i]) for i, cell in enumerate(row))
        for row in str_rows
    ]

    return "\n".join([header_line, separator_line] + data_lines)

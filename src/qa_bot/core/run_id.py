"""Run ID generation and validation utilities."""

from datetime import datetime, timezone
import re
import uuid

# Format: prefix_YYYYMMDD_HHMMSS_<8 hex characters>
RUN_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-]+_\d{8}_\d{6}_[a-f0-9]{8}$")


def generate_run_id(prefix: str = "run") -> str:
    """Generate a unique, time-ordered, filesystem-safe run identifier.

    The format is: {prefix}_YYYYMMDD_HHMMSS_{short_uuid}
    For example: run_20261130_112233_a1b2c3d4
    This ensures uniqueness, chronological sorting, and compatibility with Windows paths.
    """
    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%d_%H%M%S")
    random_suffix = uuid.uuid4().hex[:8]
    clean_prefix = re.sub(r"[^a-zA-Z0-9_\-]", "", prefix) or "run"
    return f"{clean_prefix}_{timestamp}_{random_suffix}"


def is_valid_run_id(run_id: str) -> bool:
    """Verify if a string follows the standard run ID format."""
    if not isinstance(run_id, str):
        return False
    return bool(RUN_ID_PATTERN.match(run_id))

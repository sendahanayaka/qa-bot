"""Centralized application path management for QA Bot."""

import os
from pathlib import Path
from typing import Optional


def get_default_base_data_dir() -> Path:
    """Determine the default base data directory for Windows.

    Uses %LOCALAPPDATA%/qa-bot on Windows, with fallback to ~/.qa-bot.
    """
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "qa-bot"
    return Path.home() / ".qa-bot"


def get_default_config_dir() -> Path:
    """Determine the default config directory for Windows.

    Uses %APPDATA%/qa-bot on Windows, with fallback to ~/.qa-bot/config.
    """
    app_data = os.environ.get("APPDATA")
    if app_data:
        return Path(app_data) / "qa-bot"
    return Path.home() / ".qa-bot" / "config"


class AppPaths:
    """Manages all filesystem directories used by QA Bot.

    Ensures consistent storage for configs, runs, reports, screenshots,
    logs, and temporary data with support for custom base directories.
    """

    def __init__(
        self,
        base_dir: Optional[Path | str] = None,
        config_dir: Optional[Path | str] = None,
    ) -> None:
        if base_dir is not None:
            self._base_dir = Path(base_dir).resolve()
        else:
            self._base_dir = get_default_base_data_dir().resolve()

        if config_dir is not None:
            self._config_dir = Path(config_dir).resolve()
        else:
            self._config_dir = get_default_config_dir().resolve()

    @property
    def base_dir(self) -> Path:
        """Root data directory."""
        return self._base_dir

    @property
    def config_dir(self) -> Path:
        """User configuration directory."""
        return self._config_dir

    @property
    def runs_dir(self) -> Path:
        """Directory where per-run data and artifacts are stored."""
        return self._base_dir / "runs"

    @property
    def reports_dir(self) -> Path:
        """Directory where generated reports (HTML, JSON, CSV) are stored."""
        return self._base_dir / "reports"

    @property
    def screenshots_dir(self) -> Path:
        """Directory for global screenshots and baseline comparisons."""
        return self._base_dir / "screenshots"

    @property
    def logs_dir(self) -> Path:
        """Directory where application logs are stored."""
        return self._base_dir / "logs"

    @property
    def history_dir(self) -> Path:
        """Directory where persistent SQLite execution history is stored."""
        return self._base_dir / "history"

    @property
    def history_db_path(self) -> Path:
        """Path to the persistent SQLite execution history database."""
        return self.history_dir / "qa_bot_history.sqlite3"

    @property
    def workflows_dir(self) -> Path:
        """Directory where saved workflow definitions and versions are stored."""
        return self._base_dir / "workflows"

    @property
    def backups_dir(self) -> Path:
        """Directory where optional SQLite history backups are stored."""
        return self._base_dir / "backups"

    @property
    def data_dir(self) -> Path:
        """Directory for internal database and cache files."""
        return self._base_dir / "data"

    def ensure_directories(self) -> None:
        """Create all required application directories if they do not exist."""
        for directory in [
            self.base_dir,
            self.config_dir,
            self.runs_dir,
            self.reports_dir,
            self.screenshots_dir,
            self.logs_dir,
            self.history_dir,
            self.workflows_dir,
            self.backups_dir,
            self.data_dir,
        ]:
            directory.mkdir(parents=True, exist_ok=True)

    def get_run_dir(self, run_id: str, create: bool = False) -> Path:
        """Get the specific directory for a run, validating against path traversal."""
        path = self.resolve_run_dir_safe(run_id)
        if create:
            path.mkdir(parents=True, exist_ok=True)
            (path / "screenshots").mkdir(parents=True, exist_ok=True)
            (path / "reports").mkdir(parents=True, exist_ok=True)
            (path / "logs").mkdir(parents=True, exist_ok=True)
            (path / "artifacts").mkdir(parents=True, exist_ok=True)
        return path

    def resolve_run_dir_safe(self, run_id: str) -> Path:
        """Validate run_id and ensure the resulting path stays strictly inside runs_dir."""
        if (
            not run_id
            or not isinstance(run_id, str)
            or "/" in run_id
            or "\\" in run_id
            or ".." in run_id
            or "\x00" in run_id
            or run_id in (".", "..")
        ):
            raise ValueError(f"Invalid run ID '{run_id}': path traversal or illegal characters detected.")

        runs_root = self.runs_dir.resolve()
        candidate = (runs_root / run_id).resolve()
        if not candidate.is_relative_to(runs_root) or candidate == runs_root:
            raise ValueError(f"Invalid run ID '{run_id}': resolves outside runs directory.")
        return candidate

    def get_run_reports_dir(self, run_id: str, create: bool = False) -> Path:
        """Get the reports directory for a specific run."""
        path = self.resolve_run_dir_safe(run_id) / "reports"
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def get_run_json_path(self, run_id: str) -> Path:
        """Get path to runs/<run_id>/run.json."""
        return self.resolve_run_dir_safe(run_id) / "run.json"

    def get_run_events_path(self, run_id: str) -> Path:
        """Get path to runs/<run_id>/events.jsonl."""
        return self.resolve_run_dir_safe(run_id) / "events.jsonl"

    def get_run_report_html_path(self, run_id: str) -> Path:
        """Get path to runs/<run_id>/reports/report.html."""
        return self.resolve_run_dir_safe(run_id) / "reports" / "report.html"

    def get_run_report_json_path(self, run_id: str) -> Path:
        """Get path to runs/<run_id>/reports/report.json."""
        return self.resolve_run_dir_safe(run_id) / "reports" / "report.json"

    def get_run_screenshots_dir(self, run_id: str, create: bool = False) -> Path:
        """Get the screenshots directory for a specific run."""
        path = self.resolve_run_dir_safe(run_id) / "screenshots"
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def get_run_downloads_dir(self, run_id: str, create: bool = False) -> Path:
        """Get the restricted downloads directory for a specific run."""
        path = self.resolve_run_dir_safe(run_id) / "downloads"
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def get_run_logs_dir(self, run_id: str, create: bool = False) -> Path:
        """Get the logs directory for a specific run."""
        path = self.resolve_run_dir_safe(run_id) / "logs"
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def get_log_file(self, filename: Optional[str] = None) -> Path:
        """Get path to an application log file."""
        return self.logs_dir / (filename or "qa-bot.log")

    def get_default_config_file(self) -> Path:
        """Get default path to the user's config file."""
        return self.config_dir / "config.toml"

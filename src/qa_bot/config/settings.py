"""Typed configuration models for QA Bot."""

from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class BrowserConfig(BaseModel):
    """Browser engine configuration (CDP-based, no Playwright/Selenium)."""

    model_config = ConfigDict(extra="ignore")

    # Headed visible execution by default as specified in QA Bot Proposal
    headless: bool = Field(default=False, description="Run browser in headless mode if True; defaults to headed")
    channel: str = Field(default="chrome", description="Chromium browser channel (chrome, edge, or auto)")
    executable_path: Optional[str] = Field(default=None, description="Explicit path to Chrome or Edge executable")
    cdp_port: int = Field(default=0, description="Remote debugging port (0 = dynamically allocate free port)")
    startup_timeout_seconds: int = Field(default=15, description="Timeout in seconds for browser launch and CDP readiness")
    default_timeout_seconds: int = Field(default=30, description="Default timeout for browser operations")
    action_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0, description="Per-action timeout in seconds")
    navigation_timeout_seconds: float = Field(default=20.0, ge=2.0, le=180.0, description="Per-navigation timeout in seconds")
    recovery_timeout_seconds: float = Field(default=8.0, ge=1.0, le=60.0, description="Timeout in seconds for a single element/DOM recovery attempt")


class DesktopConfig(BaseModel):
    """Windows native desktop automation configuration."""

    model_config = ConfigDict(extra="ignore")

    backend: str = Field(default="uia", description="Desktop accessibility backend (uia or win32)")
    action_delay_ms: int = Field(default=100, ge=0, le=5000, description="Delay between native actions in milliseconds")
    ocr_enabled: bool = Field(default=True, description="Enable optional OCR visual assistance when semantic targeting is unavailable")
    tesseract_cmd: Optional[str] = Field(default=None, description="Optional explicit path to tesseract.exe binary")
    ocr_min_confidence: float = Field(default=60.0, ge=0.0, le=100.0, description="Minimum OCR confidence (0-100) for target matching")
    coordinate_fallback_enabled: bool = Field(default=True, description="Allow guarded coordinate fallback when semantic targeting is unavailable")
    screenshot_stale_seconds: float = Field(default=5.0, ge=0.5, le=60.0, description="Maximum age in seconds for screenshot evidence used in coordinate fallback")


class AIConfig(BaseModel):
    """AI agent and model provider configuration."""

    model_config = ConfigDict(extra="ignore")

    openrouter_api_key: Optional[str] = Field(default=None, description="OpenRouter API key (do not commit to git)")
    openrouter_model: str = Field(
        default="anthropic/claude-3.5-sonnet",
        description="Default model identifier to query via OpenRouter",
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description="Base URL for OpenRouter API requests",
    )
    openrouter_timeout_seconds: int = Field(
        default=45,
        description="HTTP request timeout in seconds for OpenRouter API calls",
    )


class SafetyConfig(BaseModel):
    """Safety bounds, execution limits, and human-in-the-loop controls."""

    model_config = ConfigDict(extra="ignore")

    require_approval: bool = Field(
        default=True,
        description="Require interactive user approval before executing consequential actions",
    )
    max_steps_per_run: int = Field(default=50, description="Safety bound on maximum steps allowed in a single run")
    timeout_seconds: int = Field(default=600, description="Maximum execution timeout in seconds")
    min_remaining_time_for_recovery_seconds: float = Field(
        default=12.0,
        ge=0.0,
        le=120.0,
        description="Minimum remaining execution time (seconds) required to attempt recovery or replanning",
    )
    allowed_domains: List[str] = Field(
        default_factory=list,
        description="Allowlist of allowed domains for browser navigation (empty means all allowed)",
    )
    allowed_apps: List[str] = Field(
        default_factory=list,
        description="Allowlist of allowed desktop application executable names",
    )


class ReportsConfig(BaseModel):
    """Report output settings."""

    model_config = ConfigDict(extra="ignore")

    generate_html: bool = Field(default=True, description="Generate HTML reports upon run completion")
    generate_json: bool = Field(default=True, description="Generate structured JSON reports upon run completion")
    generate_csv: bool = Field(default=False, description="Generate optional CSV report")


class ScanConfig(BaseModel):
    """Autonomous website scanning defaults and safety limits."""

    model_config = ConfigDict(extra="ignore")

    max_pages: int = Field(default=10, ge=1, le=200, description="Maximum number of pages to visit per scan")
    max_depth: int = Field(default=2, ge=0, le=10, description="Maximum BFS link depth from starting URL")
    timeout_seconds: int = Field(default=180, ge=5, le=3600, description="Maximum total scan duration in seconds")
    navigation_timeout_seconds: int = Field(default=20, ge=3, le=120, description="Per-page navigation timeout in seconds")
    page_inspection_timeout_seconds: int = Field(default=15, ge=3, le=120, description="Per-page DOM inspection timeout")
    scope: str = Field(default="same-origin", description="Crawl scope: 'same-origin' or 'allowlist'")
    request_pacing_ms: int = Field(default=250, ge=0, le=10000, description="Delay between page navigations in ms")
    max_tests: int = Field(default=15, ge=0, le=100, description="Maximum safe tests to execute per scan")
    execute_safe_tests: bool = Field(default=True, description="Execute low-risk verified tests after discovery")


class QABotConfig(BaseModel):
    """Top-level configuration for QA Bot."""

    model_config = ConfigDict(extra="ignore")

    log_level: str = Field(default="INFO", description="Log level: DEBUG, INFO, WARNING, ERROR, CRITICAL")
    data_dir: Optional[str] = Field(default=None, description="Custom base data directory override")
    config_path: Optional[str] = Field(default=None, description="Path to active configuration file")

    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    reports: ReportsConfig = Field(default_factory=ReportsConfig)
    scan: ScanConfig = Field(default_factory=ScanConfig)

"""Configuration loading with strict precedence:
CLI options > environment variables > local configuration file > application defaults.
"""

import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, Mapping, Optional, Tuple

from dotenv import dotenv_values

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # type: ignore

from pydantic import ValidationError

from qa_bot.config.settings import QABotConfig
from qa_bot.paths.manager import AppPaths


class ConfigurationError(Exception):
    """Raised when configuration file parsing or validation fails."""
    pass


def find_default_config_file() -> Optional[Path]:
    """Search for a configuration file in standard locations."""
    # 1. Current working directory
    cwd = Path.cwd()
    for candidate_name in ["qa_bot.toml", "qa-bot.toml", ".qa-bot.toml", "qa_bot.json"]:
        candidate = cwd / candidate_name
        if candidate.is_file():
            return candidate

    # 2. User AppData configuration directory
    paths = AppPaths()
    user_config = paths.get_default_config_file()
    if user_config.is_file():
        return user_config

    return None


def parse_config_file(file_path: Path) -> Dict[str, Any]:
    """Read and parse a TOML or JSON configuration file."""
    if not file_path.is_file():
        raise ConfigurationError(f"Configuration file not found: {file_path}")

    try:
        content = file_path.read_text(encoding="utf-8")
        if file_path.suffix.lower() == ".json":
            return json.loads(content)
        return tomllib.loads(content)
    except Exception as exc:
        raise ConfigurationError(f"Failed to parse configuration file '{file_path}': {exc}") from exc


def get_env_overrides(env_map: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Extract QA_BOT_* and OPENROUTER_* variables from env_map (defaults to os.environ)."""
    source = os.environ if env_map is None else env_map
    overrides: Dict[str, Any] = {}
    browser: Dict[str, Any] = {}
    desktop: Dict[str, Any] = {}
    ai: Dict[str, Any] = {}
    safety: Dict[str, Any] = {}
    reports: Dict[str, Any] = {}
    scan: Dict[str, Any] = {}

    def _as_bool(val: str) -> bool:
        return val.strip().lower() in ("1", "true", "yes", "on")

    def _as_int(val: str, default: int) -> int:
        try:
            return int(val.strip())
        except ValueError:
            return default

    # Top-level
    if "QA_BOT_LOG_LEVEL" in source:
        overrides["log_level"] = source["QA_BOT_LOG_LEVEL"].upper()
    if "QA_BOT_DATA_DIR" in source:
        overrides["data_dir"] = source["QA_BOT_DATA_DIR"]

    # Browser
    if "QA_BOT_BROWSER_HEADLESS" in source:
        browser["headless"] = _as_bool(source["QA_BOT_BROWSER_HEADLESS"])
    if "QA_BOT_BROWSER_CHANNEL" in source:
        browser["channel"] = source["QA_BOT_BROWSER_CHANNEL"]
    if "QA_BOT_BROWSER_EXECUTABLE_PATH" in source:
        browser["executable_path"] = source["QA_BOT_BROWSER_EXECUTABLE_PATH"]
    if "QA_BOT_BROWSER_CDP_PORT" in source:
        browser["cdp_port"] = _as_int(source["QA_BOT_BROWSER_CDP_PORT"], 0)
    if "QA_BOT_BROWSER_STARTUP_TIMEOUT" in source:
        browser["startup_timeout_seconds"] = _as_int(source["QA_BOT_BROWSER_STARTUP_TIMEOUT"], 15)
    if "QA_BOT_BROWSER_TIMEOUT" in source:
        browser["default_timeout_seconds"] = _as_int(source["QA_BOT_BROWSER_TIMEOUT"], 30)

    # Desktop
    if "QA_BOT_DESKTOP_BACKEND" in source:
        desktop["backend"] = source["QA_BOT_DESKTOP_BACKEND"]

    # AI (supports both OPENROUTER_* and QA_BOT_OPENROUTER_*)
    if source.get("OPENROUTER_API_KEY"):
        ai["openrouter_api_key"] = source["OPENROUTER_API_KEY"]
    if source.get("QA_BOT_OPENROUTER_API_KEY"):
        ai["openrouter_api_key"] = source["QA_BOT_OPENROUTER_API_KEY"]
    if source.get("OPENROUTER_MODEL"):
        ai["openrouter_model"] = source["OPENROUTER_MODEL"]
    if source.get("QA_BOT_OPENROUTER_MODEL"):
        ai["openrouter_model"] = source["QA_BOT_OPENROUTER_MODEL"]
    if source.get("QA_BOT_OPENROUTER_TIMEOUT"):
        ai["openrouter_timeout_seconds"] = _as_int(source["QA_BOT_OPENROUTER_TIMEOUT"], 45)

    # Safety
    if "QA_BOT_REQUIRE_APPROVAL" in source:
        safety["require_approval"] = _as_bool(source["QA_BOT_REQUIRE_APPROVAL"])
    if "QA_BOT_MAX_STEPS" in source:
        safety["max_steps_per_run"] = _as_int(source["QA_BOT_MAX_STEPS"], 50)
    if "QA_BOT_TIMEOUT_SECONDS" in source:
        safety["timeout_seconds"] = _as_int(source["QA_BOT_TIMEOUT_SECONDS"], 600)

    # Reports
    if "QA_BOT_GENERATE_HTML" in source:
        reports["generate_html"] = _as_bool(source["QA_BOT_GENERATE_HTML"])
    if "QA_BOT_GENERATE_JSON" in source:
        reports["generate_json"] = _as_bool(source["QA_BOT_GENERATE_JSON"])
    if "QA_BOT_GENERATE_CSV" in source:
        reports["generate_csv"] = _as_bool(source["QA_BOT_GENERATE_CSV"])

    # Scan
    if "QA_BOT_SCAN_MAX_PAGES" in source:
        scan["max_pages"] = _as_int(source["QA_BOT_SCAN_MAX_PAGES"], 10)
    if "QA_BOT_SCAN_MAX_DEPTH" in source:
        scan["max_depth"] = _as_int(source["QA_BOT_SCAN_MAX_DEPTH"], 2)
    if "QA_BOT_SCAN_TIMEOUT_SECONDS" in source:
        scan["timeout_seconds"] = _as_int(source["QA_BOT_SCAN_TIMEOUT_SECONDS"], 180)
    if "QA_BOT_SCAN_NAV_TIMEOUT" in source:
        scan["navigation_timeout_seconds"] = _as_int(source["QA_BOT_SCAN_NAV_TIMEOUT"], 20)
    if "QA_BOT_SCAN_SCOPE" in source:
        scan["scope"] = source["QA_BOT_SCAN_SCOPE"]
    if "QA_BOT_SCAN_PACING_MS" in source:
        scan["request_pacing_ms"] = _as_int(source["QA_BOT_SCAN_PACING_MS"], 250)

    if browser:
        overrides["browser"] = browser
    if desktop:
        overrides["desktop"] = desktop
    if ai:
        overrides["ai"] = ai
    if safety:
        overrides["safety"] = safety
    if reports:
        overrides["reports"] = reports
    if scan:
        overrides["scan"] = scan

    return overrides


def _deep_merge(base: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge dictionary updates into base."""
    merged = dict(base)
    for key, value in update.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        elif value is not None:
            merged[key] = value
    return merged


def find_dotenv_file() -> Optional[Path]:
    """Locate a .env file in the current working directory."""
    candidate = Path.cwd() / ".env"
    return candidate if candidate.is_file() else None


def load_config(
    config_file_path: Optional[Path | str] = None,
    cli_overrides: Optional[Dict[str, Any]] = None,
    dotenv_path: Optional[Path | str] = None,
) -> Tuple[QABotConfig, Dict[str, str]]:
    """Load configuration respecting precedence:
    CLI options > environment variables > .env file > local configuration file > application defaults.

    Returns:
        Tuple of (QABotConfig instance, sources dictionary detailing origin of active values)
    """
    sources: Dict[str, str] = {}
    config_dict: Dict[str, Any] = {}

    # 1. Base defaults from QABotConfig
    default_config = QABotConfig()
    config_dict = default_config.model_dump()
    for k in config_dict:
        sources[k] = "default"

    # 2. Local configuration file
    active_config_path: Optional[Path] = None
    if config_file_path:
        active_config_path = Path(config_file_path).resolve()
        if not active_config_path.exists():
            raise ConfigurationError(f"Specified configuration file does not exist: {active_config_path}")
    elif "QA_BOT_CONFIG" in os.environ and os.environ["QA_BOT_CONFIG"]:
        active_config_path = Path(os.environ["QA_BOT_CONFIG"]).resolve()
        if not active_config_path.exists():
            raise ConfigurationError(f"Configuration file in QA_BOT_CONFIG does not exist: {active_config_path}")
    else:
        active_config_path = find_default_config_file()

    if active_config_path and active_config_path.is_file():
        file_data = parse_config_file(active_config_path)
        config_dict = _deep_merge(config_dict, file_data)
        config_dict["config_path"] = str(active_config_path)
        for k in file_data:
            sources[k] = f"file ({active_config_path.name})"

    # 3. Project .env file (overridden by real environment variables)
    active_dotenv = Path(dotenv_path).resolve() if dotenv_path else find_dotenv_file()
    if active_dotenv and active_dotenv.is_file():
        raw_dotenv = {k: v for k, v in dotenv_values(active_dotenv).items() if v is not None}
        dotenv_overrides = get_env_overrides(raw_dotenv)
        if dotenv_overrides:
            config_dict = _deep_merge(config_dict, dotenv_overrides)
            for k in dotenv_overrides:
                sources[k] = f"dotenv ({active_dotenv.name})"

    # 4. Environment variables
    env_overrides = get_env_overrides(os.environ)
    if env_overrides:
        config_dict = _deep_merge(config_dict, env_overrides)
        for k in env_overrides:
            sources[k] = "environment"

    # 4. CLI options
    if cli_overrides:
        # Filter out None values from CLI options
        clean_cli = {k: v for k, v in cli_overrides.items() if v is not None}
        config_dict = _deep_merge(config_dict, clean_cli)
        for k in clean_cli:
            sources[k] = "cli"

    try:
        validated_config = QABotConfig.model_validate(config_dict)
    except ValidationError as err:
        raise ConfigurationError(f"Configuration validation failed: {err}") from err

    return validated_config, sources

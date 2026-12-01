"""Tests for configuration loading, overrides, and precedence."""

import os
from pathlib import Path
import pytest

from qa_bot.config.loader import ConfigurationError, load_config
from qa_bot.config.settings import QABotConfig


def test_default_config():
    config, sources = load_config()
    assert isinstance(config, QABotConfig)
    assert config.log_level == "INFO"
    assert config.browser.headless is False  # Headed by default as required
    assert config.browser.channel == "chrome"
    assert config.safety.require_approval is True
    assert config.safety.max_steps_per_run == 50
    assert sources["log_level"] == "default"


def test_config_from_file(tmp_path):
    cfg_file = tmp_path / "test_config.toml"
    cfg_file.write_text(
        """
log_level = "DEBUG"

[browser]
headless = true
channel = "edge"
cdp_port = 9333

[safety]
max_steps_per_run = 100
""",
        encoding="utf-8",
    )

    config, sources = load_config(config_file_path=cfg_file)
    assert config.log_level == "DEBUG"
    assert config.browser.headless is True
    assert config.browser.channel == "edge"
    assert config.browser.cdp_port == 9333
    assert config.safety.max_steps_per_run == 100
    assert "file" in sources["log_level"]
    assert "file" in sources["browser"]


def test_env_var_override(monkeypatch, tmp_path):
    # Set file config
    cfg_file = tmp_path / "qa_bot.toml"
    cfg_file.write_text('log_level = "WARNING"\n', encoding="utf-8")

    # Set env var
    monkeypatch.setenv("QA_BOT_LOG_LEVEL", "ERROR")
    monkeypatch.setenv("QA_BOT_BROWSER_HEADLESS", "true")
    monkeypatch.setenv("QA_BOT_MAX_STEPS", "75")

    config, sources = load_config(config_file_path=cfg_file)
    # Env var should override file
    assert config.log_level == "ERROR"
    assert config.browser.headless is True
    assert config.safety.max_steps_per_run == 75
    assert sources["log_level"] == "environment"


def test_cli_override_highest_precedence(monkeypatch, tmp_path):
    # 1. File says WARNING
    cfg_file = tmp_path / "qa_bot.toml"
    cfg_file.write_text('log_level = "WARNING"\n', encoding="utf-8")

    # 2. Env says ERROR
    monkeypatch.setenv("QA_BOT_LOG_LEVEL", "ERROR")

    # 3. CLI says DEBUG
    cli_overrides = {"log_level": "DEBUG"}

    config, sources = load_config(config_file_path=cfg_file, cli_overrides=cli_overrides)

    # CLI wins: CLI > Env > File > Default
    assert config.log_level == "DEBUG"
    assert sources["log_level"] == "cli"


def test_nonexistent_config_file_raises_error():
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(config_file_path="non_existent_file_path.toml")
    assert "does not exist" in str(exc_info.value)


def test_malformed_config_file_raises_error(tmp_path):
    bad_file = tmp_path / "bad.toml"
    bad_file.write_text("invalid [ [ toml syntax :::", encoding="utf-8")

    with pytest.raises(ConfigurationError) as exc_info:
        load_config(config_file_path=bad_file)
    assert "Failed to parse" in str(exc_info.value)

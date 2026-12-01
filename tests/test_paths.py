"""Tests for application path management and directory creation."""

from pathlib import Path
from qa_bot.paths.manager import AppPaths, get_default_base_data_dir, get_default_config_dir


def test_default_paths():
    base = get_default_base_data_dir()
    config = get_default_config_dir()

    assert isinstance(base, Path)
    assert isinstance(config, Path)
    assert "qa-bot" in str(base).lower()


def test_custom_app_paths(tmp_path):
    custom_base = tmp_path / "custom_data"
    custom_config = tmp_path / "custom_config"

    paths = AppPaths(base_dir=custom_base, config_dir=custom_config)

    assert paths.base_dir == custom_base.resolve()
    assert paths.config_dir == custom_config.resolve()
    assert paths.runs_dir == custom_base.resolve() / "runs"
    assert paths.reports_dir == custom_base.resolve() / "reports"
    assert paths.screenshots_dir == custom_base.resolve() / "screenshots"
    assert paths.logs_dir == custom_base.resolve() / "logs"
    assert paths.data_dir == custom_base.resolve() / "data"


def test_ensure_directories(tmp_path):
    custom_base = tmp_path / "app_data"
    custom_config = tmp_path / "app_config"
    paths = AppPaths(base_dir=custom_base, config_dir=custom_config)

    assert not paths.base_dir.exists()
    assert not paths.runs_dir.exists()
    assert not paths.reports_dir.exists()

    paths.ensure_directories()

    assert paths.base_dir.is_dir()
    assert paths.config_dir.is_dir()
    assert paths.runs_dir.is_dir()
    assert paths.reports_dir.is_dir()
    assert paths.screenshots_dir.is_dir()
    assert paths.logs_dir.is_dir()
    assert paths.data_dir.is_dir()


def test_run_directory_creation(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "data")
    paths.ensure_directories()

    run_id = "run_20261130_120000_12345678"
    run_dir = paths.get_run_dir(run_id, create=True)

    assert run_dir.is_dir()
    assert (run_dir / "screenshots").is_dir()
    assert (run_dir / "logs").is_dir()
    assert (run_dir / "artifacts").is_dir()


def test_log_file_path(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "data")
    log_file = paths.get_log_file("test.log")
    assert log_file == paths.logs_dir / "test.log"

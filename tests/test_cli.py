"""Tests for QA Bot command-line interface."""

from click.testing import CliRunner
from qa_bot import __version__
from qa_bot.cli.main import cli


def test_cli_help():
    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "QA Bot" in result.output
    # Check that all 5 command groups are listed
    assert "scan" in result.output
    assert "test" in result.output
    assert "run" in result.output
    assert "reports" in result.output
    assert "config" in result.output


def test_cli_version():
    runner = CliRunner()
    result = runner.invoke(cli, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output
    assert "qa-bot" in result.output


def test_scan_command_help():
    runner = CliRunner()
    result = runner.invoke(cli, ["scan", "--help"])
    assert result.exit_code == 0
    assert "Autonomous Scan" in result.output
    assert "--url" in result.output


def test_scan_command_valid_url(tmp_path):
    from unittest.mock import patch
    from qa_bot.core.status import RunStatus
    from qa_bot.scan.models import ScanStopReason, ScanSummary

    mock_summary = ScanSummary(
        run_id="scan_test_001",
        status=RunStatus.COMPLETED,
        start_url="https://example.com/",
        scope="same-origin",
        limits={"max_pages": 10},
        reached={"pages_visited": 1},
        stop_reason=ScanStopReason.COMPLETED_DISCOVERY,
        ai_status_message="Deterministic only",
    )
    runner = CliRunner()
    with patch("qa_bot.cli.scan.AutonomousScanOrchestrator.run", return_value=mock_summary):
        result = runner.invoke(cli, ["--data-dir", str(tmp_path / "qa_data"), "scan", "--url", "https://example.com"])
    assert result.exit_code == 0
    assert "Autonomous Scan target: https://example.com/" in result.output
    assert "Scan Status: COMPLETED" in result.output


def test_scan_command_invalid_url():
    runner = CliRunner()
    result = runner.invoke(cli, ["scan", "--url", "not-a-valid-url"])
    assert result.exit_code != 0
    assert "not a valid HTTP or HTTPS URL" in result.output


def test_test_command_help():
    runner = CliRunner()
    result = runner.invoke(cli, ["test", "--help"])
    assert result.exit_code == 0
    assert "Task-Guided Testing" in result.output
    assert "--url" in result.output
    assert "--goal" in result.output


def test_test_command_execution(monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from qa_bot.ai.models import GuidedTestResult
    from qa_bot.core.status import RunStatus

    fake_agent = MagicMock()
    fake_agent.run.return_value = GuidedTestResult(
        run_id="run_test_cli_1",
        status=RunStatus.COMPLETED,
        goal="Check login button",
        goal_verified=True,
        steps_executed=1,
        summary="Verified",
    )
    monkeypatch.setattr("qa_bot.cli.test.OpenRouterProvider", lambda **kw: MagicMock())
    monkeypatch.setattr("qa_bot.cli.test.BrowserEngine", lambda **kw: MagicMock())
    monkeypatch.setattr("qa_bot.cli.test.TaskGuidedAgent", lambda **kw: fake_agent)

    runner = CliRunner()
    # Direct invocation: qa-bot test --url ... --goal ...
    res_direct = runner.invoke(
        cli,
        ["--data-dir", str(tmp_path), "test", "--url", "https://example.com", "--goal", "Check login button"],
    )
    assert res_direct.exit_code == 0, res_direct.output
    assert "Task-Guided Test" in res_direct.output
    assert "Check login button" in res_direct.output

    # Backward-compatible invocation: qa-bot test guided --url ... --goal ...
    res_guided = runner.invoke(
        cli,
        ["--data-dir", str(tmp_path), "test", "guided", "--url", "https://example.com", "--goal", "Check login button"],
    )
    assert res_guided.exit_code == 0, res_guided.output
    assert "Task-Guided Test" in res_guided.output
    assert fake_agent.run.call_count == 2


def test_test_command_missing_goal():
    runner = CliRunner()
    result = runner.invoke(cli, ["test", "--url", "https://example.com"])
    assert result.exit_code != 0
    assert "natural-language goal is required" in result.output


def test_run_command_help():
    runner = CliRunner()
    result = runner.invoke(cli, ["run", "--help"])
    assert result.exit_code == 0
    assert "Workflow Replay" in result.output
    assert "--workflow" in result.output


def test_run_command_nonexistent_file():
    runner = CliRunner()
    result = runner.invoke(cli, ["run", "--workflow", "missing_file.json"])
    assert result.exit_code != 0
    assert "does not exist" in result.output


def test_reports_commands(tmp_path):
    runner = CliRunner()
    data_dir = tmp_path / "qa_data"

    # List reports (empty)
    result = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "list"])
    assert result.exit_code == 0
    assert "No runs directory found" in result.output or "No execution runs found" in result.output

    # Show non-existent report -> useful error
    result = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "show", "run_123"])
    assert result.exit_code != 0
    assert "not found" in result.output

    # Open non-existent report -> useful error
    result = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "open", "run_123"])
    assert result.exit_code != 0
    assert "not found" in result.output


def test_config_commands(tmp_path):
    runner = CliRunner()
    data_dir = tmp_path / "custom_data"

    # config show
    result = runner.invoke(cli, ["--data-dir", str(data_dir), "config", "show"])
    assert result.exit_code == 0
    assert "QA Bot Active Configuration" in result.output
    assert "headless:                False" in result.output

    # config paths
    result = runner.invoke(cli, ["--data-dir", str(data_dir), "config", "paths"])
    assert result.exit_code == 0
    assert "QA Bot Application Paths" in result.output
    assert str(data_dir) in result.output

    # config init
    target_config = tmp_path / "new_qa_bot.toml"
    result = runner.invoke(cli, ["config", "init", "--path", str(target_config)])
    assert result.exit_code == 0
    assert target_config.is_file()
    assert "QA Bot Configuration File" in target_config.read_text(encoding="utf-8")

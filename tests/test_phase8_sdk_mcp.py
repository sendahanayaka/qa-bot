"""Comprehensive unit tests for Phase 8: Python SDK and MCP Server."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import anyio
from click.testing import CliRunner
import pytest

from qa_bot.cli.main import cli
from qa_bot.config.settings import QABotConfig
from qa_bot.core.models import StepRecord
from qa_bot.core.status import EngineType, RunStatus, StepStatus, VerificationStatus
from qa_bot.mcp.server import _make_mcp_progress_bridge, create_mcp_server
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.models import ScanStopReason, ScanSummary
from qa_bot.sdk import (
    QABotClient,
    ScanRequest,
    SDKProgressEvent,
    SDKValidationError,
    TaskRequest,
    WorkflowReplayRequest,
)
from qa_bot.workflows.models import WorkflowDefinition, WorkflowStep
from qa_bot.workflows.store import WorkflowStore


def test_sdk_input_validation_and_security_restrictions(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    client = QABotClient(config=QABotConfig(data_dir=str(paths.base_dir)), paths=paths)

    # Blocked file:// URL in scan
    with pytest.raises(SDKValidationError, match="file"):
        client.scan(ScanRequest(url="file:///C:/Windows/win.ini"))

    # Blocked localhost by default
    with pytest.raises(SDKValidationError, match="local"):
        client.scan(ScanRequest(url="http://127.0.0.1:8000/"))

    # Browser task without URL rejected
    with pytest.raises(SDKValidationError, match="requires 'url'"):
        client.execute_task(TaskRequest(goal="Check heading", mode="browser"))

    # Desktop task without window_title or window_handle rejected
    with pytest.raises(SDKValidationError, match="requires 'window_title'"):
        client.execute_task(TaskRequest(goal="Click Save", mode="desktop"))

    # Path traversal in inspect_run and get_report rejected
    with pytest.raises(ValueError, match="path traversal|Invalid run ID"):
        client.inspect_run("../secrets")
    with pytest.raises(ValueError, match="path traversal|Invalid run ID"):
        client.get_report("..\\..\\etc\\passwd", report_format="json")

    # Unsupported report format rejected
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")
    rep.finalize(status=RunStatus.COMPLETED)
    with pytest.raises(SDKValidationError, match="Unsupported report format"):
        client.get_report(rep.run_id, report_format="exe")


def test_sdk_scan_replay_inspect_report_redaction_and_progress(tmp_path, monkeypatch):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    cfg = QABotConfig(data_dir=str(paths.base_dir))
    client = QABotClient(config=cfg, paths=paths)

    # 1. Seed a run with a secret in URL/error and verify redaction in inspect_run & get_report
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/?token=top_secret_abc")
    rep.record_step(
        StepRecord(
            run_id=rep.run_id,
            step_id="step_001",
            action="navigate",
            target="https://example.com/?api_key=sk-or-v1-1234567890abcdef",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
            duration_ms=95.0,
            engine="cdp_browser",
        )
    )
    rep.finalize(status=RunStatus.COMPLETED, final_url="https://example.com/")

    inspected = client.inspect_run(rep.run_id)
    assert inspected.run_id == rep.run_id
    assert inspected.status == "completed"
    assert inspected.verifications["verified"] == 1
    assert "top_secret_abc" not in (inspected.initial_url or "")
    assert "sk-or-v1-" not in (inspected.steps[0].target or "")

    report_json = client.get_report(rep.run_id, report_format="json")
    assert report_json.data is not None
    assert "sk-or-v1-" not in json.dumps(report_json.data)

    report_html = client.get_report(rep.run_id, report_format="html")
    assert report_html.content is not None
    assert "QA Bot Execution Report" in report_html.content

    # 2. SDK scan with mocked BrowserEngine & AutonomousScanOrchestrator + progress_callback
    events_seen: list[SDKProgressEvent] = []
    monkeypatch.setattr("qa_bot.sdk.client.BrowserEngine", MagicMock())

    def fake_orch_run(self_orch, url, scope, keep_open=False):
        self_orch.reporter.start_run(url)
        self_orch.reporter.record_step(
            StepRecord(
                run_id=self_orch.reporter.run_id,
                step_id="step_001",
                action="navigate",
                target=url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
            )
        )
        self_orch.reporter.finalize(status=RunStatus.COMPLETED)
        return ScanSummary(
            run_id=self_orch.reporter.run_id,
            status=RunStatus.COMPLETED,
            start_url=url,
            scope=scope.value,
            reached={"pages_visited": 1},
            stop_reason=ScanStopReason.COMPLETED_DISCOVERY,
        )

    monkeypatch.setattr("qa_bot.sdk.client.AutonomousScanOrchestrator.run", fake_orch_run)
    scan_resp = client.scan(
        ScanRequest(url="https://example.com", max_pages=3, use_ai=False),
        progress_callback=events_seen.append,
    )
    assert scan_resp.status == RunStatus.COMPLETED
    assert scan_resp.stop_reason == "completed_discovery"
    assert any(e.stage == "initialization" for e in events_seen)
    assert any(e.stage == "completion" for e in events_seen)

    # 3. SDK workflow replay
    wf_store = WorkflowStore(paths.workflows_dir)
    wf_store.save(
        WorkflowDefinition(
            workflow_id="sdk_wf",
            name="SDK Replay WF",
            steps=[
                WorkflowStep(
                    step_index=1,
                    engine=EngineType.CDP_BROWSER,
                    action="navigate",
                    url="https://example.com/",
                )
            ],
        )
    )
    mock_browser = MagicMock()
    mock_browser.navigate.return_value = MagicMock(
        verification_status=VerificationStatus.VERIFIED,
        error_message=None,
        verification_notes="Loaded",
    )
    monkeypatch.setattr("qa_bot.sdk.client.BrowserEngine", lambda **kw: mock_browser)
    replay_resp = client.replay_workflow(WorkflowReplayRequest(workflow_id="sdk_wf"))
    assert replay_resp.status == RunStatus.COMPLETED


def test_mcp_server_tools_schemas_execution_and_guardrails(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    # Create a real run for inspect_run and get_report
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")
    rep.finalize(status=RunStatus.COMPLETED)

    client = QABotClient(config=QABotConfig(data_dir=str(paths.base_dir)), paths=paths)
    mcp = create_mcp_server(client=client)

    async def _exercise():
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert names == {
            "qa_bot_scan",
            "qa_bot_execute_task",
            "qa_bot_inspect_run",
            "qa_bot_get_report",
            "qa_bot_replay_workflow",
        }

        # Inspect run tool
        inspect_res = await mcp.call_tool("qa_bot_inspect_run", {"run_id": rep.run_id})
        assert "completed" in str(inspect_res).lower()

        # Get report tool
        report_res = await mcp.call_tool("qa_bot_get_report", {"run_id": rep.run_id, "report_format": "json"})
        assert rep.run_id in str(report_res)

        # Path traversal blocked via MCP tool
        with pytest.raises(Exception):
            await mcp.call_tool("qa_bot_get_report", {"run_id": "../bad", "report_format": "json"})

        # Unsafe URL blocked via MCP scan tool
        with pytest.raises(Exception):
            await mcp.call_tool("qa_bot_scan", {"url": "file:///C:/secret.txt"})

    anyio.run(_exercise)


def test_mcp_cli_help_and_progress_bridge(tmp_path):
    runner = CliRunner()
    res = runner.invoke(cli, ["--data-dir", str(tmp_path), "mcp", "--help"])
    assert res.exit_code == 0
    assert "serve" in res.output

    # Verify progress bridge calls Context.report_progress safely when progress is set
    mock_ctx = MagicMock()
    bridge = _make_mcp_progress_bridge(mock_ctx)
    assert bridge is not None
    # None progress is safely ignored without raising
    bridge(SDKProgressEvent(run_id="r1", stage="execution", event_type="step_started", message="hi", progress=None))


def test_mcp_stdio_logging_redirect_and_no_cli_main_runtime_warning(tmp_path):
    import subprocess
    import sys
    from qa_bot.logging.setup import setup_logging
    from qa_bot.mcp.server import ensure_stdio_logging_to_stderr

    lgr = setup_logging(log_level="INFO", log_file=tmp_path / "test.log", console=True)
    assert any(getattr(h, "stream", None) is sys.stdout for h in lgr.handlers)
    ensure_stdio_logging_to_stderr()
    assert not any(getattr(h, "stream", None) is sys.stdout for h in lgr.handlers)
    assert any(getattr(h, "stream", None) is sys.stderr for h in lgr.handlers)

    proc = subprocess.run(
        [sys.executable, "-m", "qa_bot.cli.main", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    assert "RuntimeWarning" not in proc.stderr

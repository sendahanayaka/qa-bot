"""Comprehensive tests for Phase 7: Persistent SQLite History, Workflows, Replay, and Analytics."""

import json
from pathlib import Path
import sqlite3
import threading
from unittest.mock import MagicMock

from click.testing import CliRunner
import pytest

from qa_bot.ai.models import TargetSpec
from qa_bot.browser.models import ActionResult, ElementInfo
from qa_bot.cli.main import cli
from qa_bot.config.settings import SafetyConfig
from qa_bot.core.models import RunRecord, ScreenshotRecord, StepRecord
from qa_bot.core.status import (
    EngineType,
    FailureCategory,
    RunStatus,
    StepStatus,
    VerificationStatus,
)
from qa_bot.desktop.engine import DesktopEngineInterface
from qa_bot.desktop.models import DesktopActionResult, DesktopControl, DesktopTargetSpec
from qa_bot.history.analytics import compute_analytics
from qa_bot.history.db import LATEST_SCHEMA_VERSION, HistoryDatabaseError, HistoryStore, _migrate_v1
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import REDACTED
from qa_bot.reporting.service import RunReporter
from qa_bot.workflows.models import (
    WorkflowDefinition,
    WorkflowParameter,
    WorkflowStep,
    WorkflowTargetMode,
)
from qa_bot.workflows.recorder import WorkflowRecorder
from qa_bot.workflows.replayer import WorkflowReplayer
from qa_bot.workflows.store import WorkflowStore, WorkflowValidationError, validate_workflow_and_params


def test_history_db_initialization_and_sequential_migration_preserves_data(tmp_path):
    db_path = tmp_path / "history" / "qa_bot_history.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Simulate an existing v1 database with historical data
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        _migrate_v1(conn)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (1, '2026-01-01T00:00:00Z')")
        conn.execute(
            """
            INSERT INTO runs (
                run_id, schema_version, status, started_at, total_steps, completed_steps, updated_at
            ) VALUES ('run_v1_legacy', '1.0', 'completed', '2026-01-01T00:00:00Z', 2, 2, '2026-01-01T00:01:00Z')
            """
        )
        conn.commit()

    # Initializing HistoryStore should migrate v1 -> LATEST_SCHEMA_VERSION and preserve the v1 row
    store = HistoryStore(db_path)
    assert store.get_schema_version() == LATEST_SCHEMA_VERSION

    loaded = store.get_run("run_v1_legacy")
    assert loaded is not None
    assert loaded["run"]["status"] == "completed"
    assert loaded["run"]["execution_mode"] == "standard"
    assert loaded["run"]["total_steps"] == 2

    # Backup test
    backup_file = tmp_path / "backups" / "backup.sqlite3"
    store.backup_database(backup_file)
    assert backup_file.is_file()


def test_persistent_run_steps_evidence_redaction_and_comparison(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    # Run 1 via RunReporter.finalize() -> auto-persists to SQLite with redaction
    rep1 = RunReporter(paths=paths, emit_terminal=False)
    rep1.start_run("https://example.com/?token=secret123")
    shot1 = paths.get_run_screenshots_dir(rep1.run_id) / "s1.png"
    shot1.parent.mkdir(parents=True, exist_ok=True)
    shot1.write_bytes(b"\x89PNG\r\n\x1a\n")
    rep1.register_screenshot(shot1, label="home", step_id="step_001", page_url="https://example.com/")
    rep1.record_step(
        StepRecord(
            run_id=rep1.run_id,
            step_id="step_001",
            action="navigate",
            target="https://example.com/?api_key=sk-secret1234567890abcdef",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
            duration_ms=120.0,
            engine="cdp_browser",
        )
    )
    rep1.finalize(status=RunStatus.COMPLETED, final_url="https://example.com/")

    # Run 2: failed desktop run
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    rep2.start_run("Notepad")
    rep2.record_step(
        StepRecord(
            run_id=rep2.run_id,
            step_id="step_001",
            action="click",
            target="MissingBtn",
            status=StepStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            error_type=FailureCategory.TARGET_NOT_FOUND.value,
            error_message="Bearer super_secret_token_999",
            duration_ms=50.0,
            engine="windows_desktop",
        )
    )
    rep2.finalize(status=RunStatus.FAILED, error_summary="Target missing")

    store = HistoryStore(paths.history_db_path)
    d1 = store.get_run(rep1.run_id)
    assert d1 is not None
    assert d1["run"]["status"] == "completed"
    assert len(d1["evidence"]) == 1
    assert d1["evidence"][0]["file_path"] == "screenshots/s1.png"
    # Secrets redacted
    assert "secret123" not in (d1["run"]["initial_url"] or "")
    assert "sk-secret" not in (d1["steps"][0]["target"] or "")

    d2 = store.get_run(rep2.run_id)
    assert d2 is not None
    assert "super_secret_token_999" not in (d2["steps"][0]["error_message"] or "")

    cmp_res = store.compare_runs(rep1.run_id, rep2.run_id)
    assert cmp_res["deltas"]["status_changed"] is True
    assert cmp_res["deltas"]["verified_steps_delta"] == -1
    assert cmp_res["run_1"]["engines"] == {"cdp_browser": 1}
    assert cmp_res["run_2"]["engines"] == {"windows_desktop": 1}


def test_workflow_recording_versioning_and_validation(tmp_path):
    store = WorkflowStore(tmp_path / "workflows")
    rec = WorkflowRecorder(workflow_id="login_flow", name="Login Flow", description="Test login")
    rec.record_step(engine=EngineType.CDP_BROWSER, action="navigate", url="{{base_url}}")
    rec.record_step(
        engine=EngineType.CDP_BROWSER,
        action="type",
        browser_target=TargetSpec(selector="#password"),
        input_text="MySuperSecretPass!",
    )
    # Bare coordinate-only desktop step must be dropped by recorder
    dropped = rec.record_step(
        engine=EngineType.VISION_FALLBACK,
        action="click",
        desktop_target=DesktopTargetSpec(x=100, y=200),
    )
    assert dropped is None

    wf = rec.build()
    wf.parameters["base_url"] = WorkflowParameter(type="string", required=True, description="Target URL")
    saved_v1 = store.save(wf)
    assert saved_v1.is_file()
    assert wf.version == 1
    # Raw password must never be stored in workflow JSON
    raw_json = saved_v1.read_text(encoding="utf-8")
    assert "MySuperSecretPass!" not in raw_json

    # Saving again auto-increments version
    saved_v2_wf = store.load("login_flow")
    store.save(saved_v2_wf)
    assert store.load("login_flow").version == 2

    # Missing required parameter rejected
    with pytest.raises(WorkflowValidationError, match="Missing required workflow parameter"):
        validate_workflow_and_params(wf, {"base_url": "https://example.com"})

    # Unsafe file:// URL rejected
    bad_wf = WorkflowDefinition(
        workflow_id="bad_url_wf",
        name="Bad URL",
        steps=[WorkflowStep(step_index=1, engine=EngineType.CDP_BROWSER, action="navigate", url="file:///C:/secret.txt")],
    )
    with pytest.raises(WorkflowValidationError, match="unsafe URL"):
        validate_workflow_and_params(bad_wf, {})

    # Bare coordinate step rejected by validator
    coord_wf = WorkflowDefinition(
        workflow_id="coord_wf",
        name="Coord WF",
        steps=[
            WorkflowStep(
                step_index=1,
                engine=EngineType.VISION_FALLBACK,
                action="click",
                desktop_target=DesktopTargetSpec(x=50, y=50),
            )
        ],
    )
    with pytest.raises(WorkflowValidationError, match="bare coordinates"):
        validate_workflow_and_params(coord_wf, {})


def test_workflow_replay_fresh_discovery_intervention_and_analytics(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    # 1. Successful browser replay with fresh target discovery
    rep = RunReporter(paths=paths, emit_terminal=False)
    mock_browser = MagicMock()
    mock_browser.is_connected = True
    mock_browser.find_elements.return_value = [
        ElementInfo(tag="button", text="Submit", selector="#submit", visible=True, enabled=True)
    ]
    mock_browser.navigate.return_value = ActionResult(
        action="navigate", dispatched=True, executed=True, verification_status=VerificationStatus.VERIFIED, verification_notes="Loaded"
    )
    mock_browser.click.return_value = ActionResult(
        action="click", dispatched=True, executed=True, verification_status=VerificationStatus.VERIFIED, verification_notes="Clicked"
    )

    wf = WorkflowDefinition(
        workflow_id="replay_browser_ok",
        name="Browser Replay",
        parameters={"url": WorkflowParameter(type="string", required=True)},
        steps=[
            WorkflowStep(step_index=1, engine=EngineType.CDP_BROWSER, action="navigate", url="{{url}}"),
            WorkflowStep(
                step_index=2,
                engine=EngineType.CDP_BROWSER,
                action="click",
                browser_target=TargetSpec(selector="#submit"),
            ),
        ],
    )
    replayer = WorkflowReplayer(
        reporter=rep,
        safety=SafetyConfig(require_approval=True),
        browser_engine=mock_browser,
        allow_local=False,
    )
    res_ok = replayer.replay(wf, {"url": "https://example.com"})
    assert res_ok.status == RunStatus.COMPLETED
    assert res_ok.steps_verified == 2
    assert mock_browser.find_elements.call_count == 1

    # 2. Desktop replay halts when fresh UIA target is missing and intervention declines
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    mock_desktop = MagicMock(spec=DesktopEngineInterface)
    mock_desktop.find_controls.return_value = []  # Target missing in fresh UIA observation
    wf_desk = WorkflowDefinition(
        workflow_id="replay_desk_missing",
        name="Desktop Replay",
        target_mode=WorkflowTargetMode.DESKTOP,
        steps=[
            WorkflowStep(
                step_index=1,
                engine=EngineType.WINDOWS_DESKTOP,
                action="click",
                desktop_target=DesktopTargetSpec(window_title="App", name="Save"),
            )
        ],
    )
    intervention_called = {"count": 0}

    def decline_intervention(_step, _reason):
        intervention_called["count"] += 1
        return False

    replayer2 = WorkflowReplayer(
        reporter=rep2,
        safety=SafetyConfig(require_approval=True),
        desktop_engine=mock_desktop,
        intervention_callback=decline_intervention,
    )
    res_fail = replayer2.replay(wf_desk, {})
    assert res_fail.status == RunStatus.FAILED
    assert intervention_called["count"] == 1
    assert mock_desktop.click.call_count == 0

    # 3. Replay interruption via cancel_event
    rep3 = RunReporter(paths=paths, emit_terminal=False)
    cancel_ev = threading.Event()
    cancel_ev.set()
    replayer3 = WorkflowReplayer(
        reporter=rep3,
        safety=SafetyConfig(require_approval=True),
        browser_engine=mock_browser,
        cancel_event=cancel_ev,
    )
    res_int = replayer3.replay(wf, {"url": "https://example.com"})
    assert res_int.status == RunStatus.INTERRUPTED

    # 4. Historical analytics computed from actual SQLite rows
    store = HistoryStore(paths.history_db_path)
    stats = compute_analytics(store)
    assert stats["total_runs"] == 3
    assert stats["completed_runs"] == 1
    assert stats["failed_runs"] == 1
    assert stats["interrupted_runs"] == 1
    assert stats["workflow_replay"]["total_runs"] == 3
    assert stats["workflow_replay"]["completed_runs"] == 1
    assert stats["workflow_replay"]["success_rate_pct"] == pytest.approx(33.33, abs=0.1)


def test_phase7_cli_history_and_workflow_commands(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    # Seed two runs via RunReporter
    rep1 = RunReporter(paths=paths, emit_terminal=False)
    rep1.start_run("https://example.com/")
    rep1.record_step(
        StepRecord(
            run_id=rep1.run_id,
            step_id="step_001",
            action="navigate",
            target="https://example.com/",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
            duration_ms=100.0,
            engine="cdp_browser",
        )
    )
    rep1.finalize(status=RunStatus.COMPLETED)

    rep2 = RunReporter(paths=paths, emit_terminal=False)
    rep2.start_run("https://example.com/missing")
    rep2.record_step(
        StepRecord(
            run_id=rep2.run_id,
            step_id="step_001",
            action="click",
            target="#btn",
            status=StepStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            error_type="target_not_found",
            duration_ms=80.0,
            engine="cdp_browser",
        )
    )
    rep2.finalize(status=RunStatus.FAILED)

    runner = CliRunner()
    base_args = ["--data-dir", str(paths.base_dir)]

    r_list = runner.invoke(cli, base_args + ["history", "list"])
    assert r_list.exit_code == 0, r_list.output
    assert rep1.run_id in r_list.output

    r_show = runner.invoke(cli, base_args + ["history", "show", rep1.run_id])
    assert r_show.exit_code == 0, r_show.output
    assert "VERIFIED" in r_show.output

    r_cmp = runner.invoke(cli, base_args + ["history", "compare", rep1.run_id, rep2.run_id])
    assert r_cmp.exit_code == 0, r_cmp.output
    assert "CHANGED" in r_cmp.output

    r_ana = runner.invoke(cli, base_args + ["history", "analytics"])
    assert r_ana.exit_code == 0, r_ana.output
    assert "2 total | 1 completed | 1 failed" in r_ana.output

    r_bak = runner.invoke(cli, base_args + ["history", "backup"])
    assert r_bak.exit_code == 0, r_bak.output
    assert "History backup created:" in r_bak.output

    r_rec = runner.invoke(
        cli,
        base_args + ["workflow", "record", "--from-run", rep1.run_id, "--name", "Example Flow", "--id", "example_flow"],
    )
    assert r_rec.exit_code == 0, r_rec.output
    assert "example_flow" in r_rec.output

    r_wlist = runner.invoke(cli, base_args + ["workflow", "list"])
    assert r_wlist.exit_code == 0, r_wlist.output
    assert "example_flow" in r_wlist.output

    r_wshow = runner.invoke(cli, base_args + ["workflow", "show", "example_flow"])
    assert r_wshow.exit_code == 0, r_wshow.output
    assert "Example Flow" in r_wshow.output

    r_wval = runner.invoke(cli, base_args + ["workflow", "validate", "example_flow"])
    assert r_wval.exit_code == 0, r_wval.output
    assert "is valid" in r_wval.output

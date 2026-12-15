"""Tests for the FastAPI web dashboard backend (Stage 3)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from qa_bot.ai.models import TargetSpec
from qa_bot.config.settings import QABotConfig
from qa_bot.core.models import ExecutionEvent, RunRecord, ScreenshotRecord, StepRecord
from qa_bot.core.status import EventType, RunStatus, StepStatus, VerificationStatus
from qa_bot.history.db import HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.generators import generate_html_report, generate_json_report
from qa_bot.sdk.models import RunExecutionResponse
from qa_bot.web.app import create_app
from qa_bot.workflows.models import WorkflowDefinition, WorkflowStep
from qa_bot.workflows.store import WorkflowStore


def _seed_sample_data(paths: AppPaths) -> str:
    run_id = "browser_20261203_seed01"
    run_dir = paths.get_run_dir(run_id, create=True)
    shot_path = paths.get_run_screenshots_dir(run_id, create=True) / "step_01_fail.png"
    Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(shot_path, format="PNG")

    record = RunRecord(
        run_id=run_id,
        status=RunStatus.FAILED,
        initial_url="https://example.com/login",
        error_summary="Step 2 failed",
        steps=[
            StepRecord(
                run_id=run_id,
                step_id="step_001",
                action="navigate",
                target="https://example.com/login",
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
                duration_ms=120.0,
            ),
            StepRecord(
                run_id=run_id,
                step_id="step_002",
                action="click",
                target="#missing-btn",
                status=StepStatus.FAILED,
                verification_status=VerificationStatus.FAILED,
                error_type="target_not_found",
                error_message="Selector #missing-btn not found",
                duration_ms=45.0,
                screenshot_references=["screenshots/step_01_fail.png"],
            ),
        ],
        events=[
            ExecutionEvent(
                run_id=run_id,
                event_type=EventType.WARNING_GENERATED,
                message="Browser alert dialog opened",
            )
        ],
        screenshots=[
            ScreenshotRecord(
                screenshot_id="shot_001",
                run_id=run_id,
                step_id="step_002",
                label="failure_step_002",
                file_path="screenshots/step_01_fail.png",
                byte_size=shot_path.stat().st_size,
                page_url="https://example.com/login",
            )
        ],
        visual_diffs=[
            {
                "baseline_path": "screenshots/step_01_fail.png",
                "current_path": "screenshots/step_01_fail.png",
                "diff_path": None,
                "passed": False,
                "diff_percentage": 12.5,
                "threshold_percentage": 1.0,
                "notes": "Visual mismatch",
            }
        ],
    )
    paths.get_run_json_path(run_id).write_text(record.model_dump_json(indent=2), encoding="utf-8")
    generate_html_report(record, run_dir, paths.get_run_report_html_path(run_id))
    generate_json_report(record, paths.get_run_report_json_path(run_id))

    store = HistoryStore(paths.history_db_path)
    store.initialize()
    store.save_run(record)

    wf_store = WorkflowStore(paths.workflows_dir)
    wf_store.save(
        WorkflowDefinition(
            workflow_id="wf_demo",
            name="Demo Flow",
            description="Sample workflow",
            steps=[
                WorkflowStep(step_index=1, action="navigate", url="https://example.com"),
                WorkflowStep(step_index=2, action="click", browser_target=TargetSpec(selector="#go")),
            ],
        )
    )
    return run_id


def test_web_api_overview_runs_screenshots_issues_workflows_analytics_env(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    run_id = _seed_sample_data(paths)

    cfg = QABotConfig(data_dir=str(paths.base_dir))
    cfg.ai.openrouter_api_key = "sk-or-v1-secret-1234567890"
    app = create_app(paths=paths, config=cfg)
    client = TestClient(app)

    # Overview
    ov = client.get("/api/overview")
    assert ov.status_code == 200
    assert ov.json()["total_executions"] == 1
    assert ov.json()["failed_executions"] == 1

    # Runs list & detail & issues
    runs = client.get("/api/runs?search=seed01")
    assert runs.status_code == 200
    assert runs.json()["total"] == 1

    detail = client.get(f"/api/runs/{run_id}")
    assert detail.status_code == 200
    d_body = detail.json()
    assert d_body["has_html_report"] is True
    assert d_body["has_json_report"] is True
    assert len(d_body["issues"]) >= 3  # step failure + warning + visual diff
    classifications = {i["classification"] for i in d_body["issues"]}
    assert "Automation Error" in classifications
    assert "Warning" in classifications
    assert "Application Defect" in classifications

    # Report downloads
    assert client.get(f"/api/runs/{run_id}/report/html").status_code == 200
    assert client.get(f"/api/runs/{run_id}/report/json").status_code == 200

    # Screenshots listing, image serving, download, and traversal protection
    shots = client.get(f"/api/screenshots?run_id={run_id}")
    assert shots.status_code == 200
    assert len(shots.json()["items"]) == 1
    assert shots.json()["items"][0]["category"] == "failure"

    img_res = client.get(f"/api/screenshots/{run_id}/step_01_fail.png")
    assert img_res.status_code == 200
    assert img_res.headers["content-type"] == "image/png"

    dl_res = client.get(f"/api/screenshots/{run_id}/step_01_fail.png?download=1")
    assert dl_res.status_code == 200
    assert "attachment" in dl_res.headers.get("content-disposition", "")

    bad_shot = client.get(f"/api/screenshots/{run_id}/..%5Crun.json")
    assert bad_shot.status_code in (400, 404)

    # Workflows
    wfs = client.get("/api/workflows")
    assert wfs.status_code == 200
    assert wfs.json()["items"][0]["workflow_id"] == "wf_demo"

    val_res = client.post("/api/workflows/wf_demo/validate", json={"parameters": {}})
    assert val_res.status_code == 200
    assert val_res.json()["valid"] is True

    # Analytics & Environment
    an = client.get("/api/analytics")
    assert an.status_code == 200
    assert an.json()["total_runs"] == 1

    env_res = client.get("/api/environment")
    assert env_res.status_code == 200
    for b in env_res.json()["browsers"]:
        assert b["executable_path"] is None


def test_web_api_auth_settings_start_and_websocket(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    monkeypatch.setenv("QA_BOT_API_TOKEN", "top-secret-token")
    monkeypatch.setenv("QA_BOT_DATA_DIR", str(paths.base_dir))

    app = create_app(paths=paths)
    client = TestClient(app)

    # Protected endpoints require token when QA_BOT_API_TOKEN is set
    assert client.get("/api/settings").status_code == 401
    assert client.post("/api/runs/start", json={"mode": "guided", "url": "https://example.com", "goal": "test"}).status_code == 401

    headers = {"Authorization": "Bearer top-secret-token"}
    settings_res = client.get("/api/settings", headers=headers)
    assert settings_res.status_code == 200
    assert "openrouter_api_key" not in settings_res.json()

    # Unsafe URL rejected cleanly
    bad_start = client.post(
        "/api/runs/start",
        headers=headers,
        json={"mode": "guided", "url": "http://127.0.0.1:8080", "goal": "test", "allow_local": False},
    )
    assert bad_start.status_code == 400

    # Mocked start_task + WebSocket streaming
    manager = app.state.execution_manager

    def _fake_start(req):
        rid = "browser_live_001"
        from qa_bot.core.cancellation import RunCancellation
        from qa_bot.web.manager import ActiveExecution

        exe = ActiveExecution(mode="task_browser", cancel_event=RunCancellation())
        exe.run_id = rid
        exe.status = "running"
        with exe.lock:
            manager._publish_locked(exe, {"run_id": rid, "event_type": "run_started", "stage": "initialization", "message": "Started"})
        manager._executions[rid] = exe
        return rid

    monkeypatch.setattr(manager, "start_task", _fake_start)
    ok_start = client.post(
        "/api/runs/start",
        headers=headers,
        json={"mode": "guided", "url": "https://example.com", "goal": "Verify homepage"},
    )
    assert ok_start.status_code == 200
    assert ok_start.json()["run_id"] == "browser_live_001"

    with client.websocket_connect("/ws/runs/browser_live_001?token=top-secret-token") as ws:
        msg = ws.receive_json()
        assert msg["run_id"] == "browser_live_001"
        assert msg["event_type"] == "run_started"


def test_websocket_replays_retained_events_and_closes_on_completion(tmp_path: Path) -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect
    from qa_bot.sdk.models import RunExecutionResponse, SDKProgressEvent

    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    app = create_app(paths=paths)
    manager = app.state.execution_manager
    client = TestClient(app)

    def run(_client, progress, _approve, _cancel):
        rid = "browser_ws_term_01"
        for index in range(600):
            progress(SDKProgressEvent(run_id=rid, stage="execution", event_type="step_started", message=str(index)))
        return RunExecutionResponse(run_id=rid, mode="task_browser", status="completed", summary="Done")

    rid = manager.start_execution("task_browser", run)
    # Wait for the producer to finish before replaying its retained snapshot.
    import time
    deadline = time.monotonic() + 5
    while not manager.is_terminal(rid) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert manager.is_terminal(rid)

    with client.websocket_connect(f"/ws/runs/{rid}") as ws:
        assert ws.receive_json()["event_type"] == "event_history_gap"
        events = [ws.receive_json() for _ in range(500)]
        assert [event["sequence"] for event in events] == list(range(102, 602))
        assert events[-1]["event_type"] == "execution_finished"
        assert events[-1]["status"] == "completed"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1000

    with client.websocket_connect(f"/ws/runs/{rid}?after=599") as ws:
        assert ws.receive_json()["sequence"] == 600
        assert ws.receive_json() == events[-1]
    assert manager.cancel(rid) is False

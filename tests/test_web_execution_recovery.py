"""Cancellation and recovery through the dashboard API and SDK workers."""

import json
import threading
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from qa_bot.browser.models import ActionResult
from qa_bot.config.settings import QABotConfig, SafetyConfig
from qa_bot.core.status import RunStatus, VerificationStatus
from qa_bot.history.db import HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.sdk.client import QABotClient
from qa_bot.web.app import create_app
from qa_bot.workflows.models import WorkflowDefinition, WorkflowStep
from qa_bot.workflows.store import WorkflowStore


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    config = QABotConfig(data_dir=str(paths.base_dir), safety=SafetyConfig(require_approval=True))
    app = create_app(paths=paths, config=config)
    monkeypatch.delenv("QA_BOT_API_TOKEN", raising=False)
    manager = app.state.execution_manager
    monkeypatch.setattr(manager, "_client", lambda: QABotClient(config=config, paths=paths))
    return TestClient(app), paths


def _assert_cancelled(client, paths, run_id, after=0):
    with client.websocket_connect(f"/ws/runs/{run_id}?after={after}") as ws:
        events = []
        while True:
            event = ws.receive_json()
            events.append(event)
            if event["event_type"] == "execution_finished":
                break
    assert [event["status"] for event in events if event.get("stage") == "completion"] == ["cancelled"]
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "cancelled"
    assert HistoryStore(paths.history_db_path).get_run(run_id)["run"]["status"] == "cancelled"
    report = client.get(f"/api/runs/{run_id}/report/json").json()
    assert report["status"] == "cancelled"
    assert [event["event_type"] for event in report["events"] if event["event_type"].startswith("run_")] == [
        "run_started", "run_cancelled",
    ]
    assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is False
    return events, report


def test_cancel_scan_during_navigation_prevents_follow_on_actions(dashboard, monkeypatch):
    client, paths = dashboard
    navigation_started = threading.Event()
    release_navigation = threading.Event()
    engine = Mock()

    def build_engine(*, reporter, **_kwargs):
        engine.start.side_effect = lambda **_opts: reporter.start_run("https://example.com/")
        engine.close.side_effect = lambda keep_open, run_status, error_summary: reporter.finalize(
            status=run_status, error_summary=error_summary,
        )
        return engine

    def navigate(url, **_kwargs):
        navigation_started.set()
        assert release_navigation.wait(10)
        return ActionResult(action="navigate", executed=True, verification_status=VerificationStatus.VERIFIED, after_url=url)

    engine.navigate.side_effect = navigate
    monkeypatch.setattr("qa_bot.sdk.client.BrowserEngine", build_engine)
    response = client.post("/api/runs/start", json={"mode": "scan", "url": "https://example.com/", "use_ai": False})
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    try:
        assert navigation_started.wait(5)
        assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is True
        assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is True
        assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "cancelling"
    finally:
        release_navigation.set()
    events, report = _assert_cancelled(client, paths, run_id)
    assert sum(event["event_type"] == "cancellation_requested" for event in events) == 1
    assert report["scan_data"]["status"] == "cancelled"
    assert report["scan_data"]["stop_reason"] == "user_cancelled"
    engine.navigate.assert_called_once()
    engine.get_dom_snapshot.assert_not_called()


def test_cancel_replay_closes_pending_approval_and_skips_remaining_actions(dashboard, monkeypatch):
    client, paths = dashboard
    engine = Mock()
    monkeypatch.setattr("qa_bot.sdk.client.BrowserEngine", lambda **_kwargs: engine)
    WorkflowStore(paths.workflows_dir).save(WorkflowDefinition(
        workflow_id="cancel_replay",
        name="Cancel replay",
        steps=[
            WorkflowStep(step_index=1, action="navigate", url="https://example.com/", is_consequential=True),
            WorkflowStep(step_index=2, action="navigate", url="https://example.com/next"),
        ],
    ))
    response = client.post("/api/workflows/cancel_replay/replay", json={})
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    with client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        while True:
            event = ws.receive_json()
            if event["event_type"] == "approval_required":
                break
    pending = client.get(f"/api/runs/{run_id}/approval").json()["pending_approval"]
    assert pending == event["approval"]
    assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is True
    assert client.get(f"/api/runs/{run_id}/approval").json()["pending_approval"] is None
    assert client.post(f"/api/runs/{run_id}/approval", json={
        "approval_id": pending["approval_id"], "decision": "approve",
    }).status_code == 409

    events, _ = _assert_cancelled(client, paths, run_id, after=event["sequence"])
    resolution = next(event for event in events if event["event_type"] == "approval_resolved")
    assert resolution["approved"] is False
    assert resolution["cancelled"] is True
    engine.navigate.assert_not_called()


@pytest.mark.parametrize("mode", ["guided", "desktop"])
def test_cancel_guided_task_during_startup_skips_planning(dashboard, monkeypatch, mode):
    client, paths = dashboard
    startup = threading.Event()
    release_startup = threading.Event()
    engine = Mock(is_connected=False)
    provider = Mock()
    monkeypatch.setattr("qa_bot.sdk.client.OpenRouterProvider", lambda **_kwargs: provider)

    def pause_startup():
        startup.set()
        assert release_startup.wait(10)

    if mode == "guided":
        def build_engine(*, reporter, **_kwargs):
            def start(initial_url):
                reporter.start_run(initial_url)
                pause_startup()

            def close(keep_open, run_status, error_summary=None):
                reporter.finalize(status=run_status, error_summary=error_summary)

            engine.start.side_effect = start
            engine.close.side_effect = close
            return engine

        monkeypatch.setattr("qa_bot.sdk.client.BrowserEngine", build_engine)
        payload = {"mode": "guided", "goal": "Check the home page", "url": "https://example.com/"}
    else:
        def select_window(**_kwargs):
            pause_startup()
            return Mock(title="Fixture")

        engine.select_window.side_effect = select_window
        monkeypatch.setattr("qa_bot.sdk.client.WindowsDesktopEngine", lambda **_kwargs: engine)
        monkeypatch.setattr("qa_bot.sdk.client.check_windows_support", lambda **_kwargs: None)
        payload = {"mode": "desktop", "testing_type": "desktop", "goal": "Check the fixture", "application": "Fixture"}

    response = client.post("/api/runs/start", json=payload)
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    try:
        assert startup.wait(5)
        assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is True
    finally:
        release_startup.set()
    _assert_cancelled(client, paths, run_id)
    assert not provider.method_calls
    if mode == "desktop":
        engine.select_window.assert_called_once()


def test_late_cancel_cannot_change_finalized_report(dashboard, monkeypatch):
    client, paths = dashboard
    manager = client.app.state.execution_manager
    finalized = threading.Event()
    release_worker = threading.Event()

    def run(sdk, progress, _approve, cancel):
        from qa_bot.sdk.models import RunExecutionResponse

        reporter = sdk._make_reporter(progress_callback=progress, cancel_event=cancel)
        reporter.start_run()
        reporter.finalize(status=RunStatus.COMPLETED)
        finalized.set()
        assert release_worker.wait(10)
        return RunExecutionResponse(run_id=reporter.run_id, mode="task_browser", status="completed")

    run_id = manager.start_execution("task_browser", run)
    try:
        assert finalized.wait(5)
        assert client.post(f"/api/runs/{run_id}/cancel").json()["cancelled"] is False
    finally:
        release_worker.set()
    with client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert ws.receive_json()["event_type"] == "run_started"
        assert ws.receive_json()["status"] == "completed"
    assert json.loads(paths.get_run_json_path(run_id).read_text(encoding="utf-8"))["status"] == "completed"

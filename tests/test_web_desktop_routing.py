"""Tests for unified Browser and Windows Desktop routing in the FastAPI backend."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from qa_bot.config.settings import QABotConfig
from qa_bot.core.status import RunStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.sdk.models import RunExecutionResponse, SDKProgressEvent, ScanRequest, TaskRequest
from qa_bot.web.app import create_app


def test_unified_start_routes_browser_scan_and_desktop_correctly(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    app = create_app(paths=paths, config=QABotConfig(data_dir=str(paths.base_dir)))
    client = TestClient(app)

    recorded_tasks: List[Dict[str, Any]] = []
    recorded_scans: List[ScanRequest] = []

    def _fake_execute_task(self, req: TaskRequest, *, progress_callback=None, approval_callback=None):
        rid = f"{req.mode}_{len(recorded_tasks) + 1}"
        recorded_tasks.append({"request": req, "has_approval_cb": approval_callback is not None})
        if progress_callback:
            progress_callback(SDKProgressEvent(run_id=rid, stage="initialization", event_type="run_started", message="Started"))
        return RunExecutionResponse(run_id=rid, mode=f"task_{req.mode}", status=RunStatus.COMPLETED.value)

    def _fake_scan(self, req: ScanRequest, *, progress_callback=None):
        rid = f"scan_{len(recorded_scans) + 1}"
        recorded_scans.append(req)
        if progress_callback:
            progress_callback(SDKProgressEvent(run_id=rid, stage="initialization", event_type="run_started", message="Scan started"))
        return RunExecutionResponse(run_id=rid, mode="autonomous_scan", status=RunStatus.COMPLETED.value)

    monkeypatch.setattr("qa_bot.sdk.client.QABotClient.execute_task", _fake_execute_task)
    monkeypatch.setattr("qa_bot.sdk.client.QABotClient.scan", _fake_scan)

    # 1. Browser Task-Guided without URL rejected (400)
    bad_browser = client.post(
        "/api/runs/start",
        json={"testing_type": "browser", "mode": "guided", "goal": "Check homepage"},
    )
    assert bad_browser.status_code == 400

    # 2. Browser Task-Guided with valid URL routes to mode="browser"
    ok_browser = client.post(
        "/api/runs/start",
        json={
            "testing_type": "browser",
            "mode": "guided",
            "url": "https://example.com",
            "goal": "Check homepage",
            "browser_channel": "edge",
        },
    )
    assert ok_browser.status_code == 200
    assert recorded_tasks[-1]["request"].mode == "browser"
    assert recorded_tasks[-1]["request"].url == "https://example.com"
    assert recorded_tasks[-1]["request"].browser_channel == "edge"
    assert recorded_tasks[-1]["has_approval_cb"] is True

    # 3. Autonomous Scan routes to client.scan
    ok_scan = client.post(
        "/api/runs/start",
        json={"testing_type": "browser", "mode": "scan", "url": "https://example.com", "max_pages": 5},
    )
    assert ok_scan.status_code == 200
    assert len(recorded_scans) == 1
    assert recorded_scans[0].url == "https://example.com/"

    # 4. Windows Desktop Testing WITHOUT url accepted and routed ONLY to mode="desktop"
    ok_desktop = client.post(
        "/api/runs/start",
        json={
            "testing_type": "desktop",
            "mode": "desktop",
            "application": "Open Windows Calculator",
            "goal": "Perform 25 + 15 and verify result",
            "desktop_backend": "uia",
            "ocr_enabled": True,
            "max_steps": 15,
            "approve_consequential": False,
        },
    )
    assert ok_desktop.status_code == 200
    desk_entry = recorded_tasks[-1]
    assert desk_entry["request"].mode == "desktop"
    assert desk_entry["request"].url is None
    assert desk_entry["request"].window_title == "Open Windows Calculator"
    assert desk_entry["request"].desktop_backend == "uia"
    assert desk_entry["has_approval_cb"] is True
    # Confirm scan count did NOT increase and no browser task was created for desktop
    assert len(recorded_scans) == 1

    # 5. Desktop without application rejected (400)
    bad_desktop = client.post(
        "/api/runs/start",
        json={"testing_type": "desktop", "mode": "desktop", "goal": "Do something"},
    )
    assert bad_desktop.status_code == 400


def test_desktop_startup_backends_slow_resolution_errors_timeout_and_cancel(tmp_path: Path, monkeypatch) -> None:
    import time
    from qa_bot.desktop.agent import DesktopTaskResult
    from qa_bot.desktop.models import WindowInfo
    from qa_bot.web.manager import ExecutionManager

    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    cfg = QABotConfig(data_dir=str(paths.base_dir))
    cfg.ai.openrouter_api_key = "sk-or-v1-test-key"
    app = create_app(paths=paths, config=cfg)
    manager: ExecutionManager = app.state.execution_manager
    client = TestClient(app)

    observed_backends: List[str] = []
    monkeypatch.setattr("qa_bot.sdk.client.check_windows_support", lambda require_pywinauto=True: None)
    monkeypatch.setattr("qa_bot.web.manager.load_config", lambda: (cfg, {}))

    def _slow_select(self, title=None, handle=None):
        observed_backends.append(self.config.backend)
        time.sleep(1.2)
        return WindowInfo(handle=1234, title="Calculator", visible=True)

    def _fake_agent_run(self, *, goal, window_title=None, window_handle=None, max_steps=None, timeout_seconds=None):
        return DesktopTaskResult(
            run_id=self.reporter.run_id,
            status=RunStatus.COMPLETED,
            goal=goal,
            window_title=window_title,
            steps_executed=1,
            summary="Completed",
        )

    monkeypatch.setattr("qa_bot.desktop.engine.WindowsDesktopEngine.select_window", _slow_select)
    monkeypatch.setattr("qa_bot.desktop.agent.DesktopTaskAgent.run", _fake_agent_run)

    # 1 & 2. UIA backend initializes immediately (even with startup_timeout=1.0 < select_window sleep 1.2!)
    manager.startup_timeout_seconds = 1.0
    res_uia = client.post(
        "/api/runs/start",
        json={
            "testing_type": "desktop",
            "mode": "desktop",
            "application": "Open Windows Calculator",
            "goal": "Add 1+1",
            "desktop_backend": "uia",
        },
    )
    assert res_uia.status_code == 200
    rid_uia = res_uia.json()["run_id"]
    assert rid_uia.startswith("desktop_")
    for _ in range(30):
        if manager.is_terminal(rid_uia):
            break
        time.sleep(0.05)
    assert "uia" in observed_backends

    # 3. Win32 Classic backend reaches WindowsDesktopEngine
    res_win32 = client.post(
        "/api/runs/start",
        json={
            "testing_type": "desktop",
            "mode": "desktop",
            "application": "Notepad",
            "goal": "Type hello",
            "desktop_backend": "win32",
        },
    )
    assert res_win32.status_code == 200
    rid_win32 = res_win32.json()["run_id"]
    for _ in range(30):
        if manager.is_terminal(rid_win32):
            break
        time.sleep(0.05)
    assert "win32" in observed_backends

    # 4. Desktop startup exception (missing API key) surfaces real error instead of timeout
    cfg_no_key = QABotConfig(data_dir=str(paths.base_dir))
    cfg_no_key.ai.openrouter_api_key = None
    monkeypatch.setattr("qa_bot.web.manager.load_config", lambda: (cfg_no_key, {}))
    bad_key_res = client.post(
        "/api/runs/start",
        json={
            "testing_type": "desktop",
            "mode": "desktop",
            "application": "Calculator",
            "goal": "Add 1+1",
            "desktop_backend": "uia",
        },
    )
    assert bad_key_res.status_code == 400
    assert "OpenRouter API key" in bad_key_res.json()["detail"]

    # 5. True startup timeout when worker never initializes sets cancel_event and raises cleanly
    monkeypatch.setattr("qa_bot.web.manager.load_config", lambda: (cfg, {}))
    manager.startup_timeout_seconds = 0.2
    cancel_seen = {"set": False}

    def _hung_worker(_c, _cb, _appr, cancel_ev):
        time.sleep(0.6)
        cancel_seen["set"] = cancel_ev.is_set()
        return RunExecutionResponse(run_id="never", mode="task_desktop", status="failed")

    try:
        manager.start_execution("task_desktop", _hung_worker)
        assert False, "Expected startup timeout RuntimeError"
    except RuntimeError as exc:
        assert "startup window" in str(exc)
    time.sleep(0.5)
    assert cancel_seen["set"] is True


def test_desktop_dynamic_start_app_discovery_and_launch(tmp_path: Path, monkeypatch) -> None:
    import json
    import subprocess
    from qa_bot.desktop.models import WindowInfo
    from qa_bot.sdk.client import QABotClient

    launched_cmds: List[List[str]] = []
    select_calls = {"n": 0}

    class _FakeEngine:
        def select_window(self, title=None, handle=None):
            select_calls["n"] += 1
            if select_calls["n"] <= 2:
                raise RuntimeError("Window not open yet")
            return WindowInfo(handle=99, title="Calculator", visible=True)

    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps([
                {"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
                {"Name": "Calculator", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
            ]),
            stderr="",
        )

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            launched_cmds.append(cmd)

    monkeypatch.setattr("qa_bot.sdk.client.shutil.which", lambda _x: None)
    monkeypatch.setattr("qa_bot.sdk.client.subprocess.run", _fake_run)
    monkeypatch.setattr("qa_bot.sdk.client.subprocess.Popen", _FakePopen)

    resolved = QABotClient._resolve_or_launch_desktop_target(
        _FakeEngine(),  # type: ignore[arg-type]
        window_title="Open Windows Calculator",
        window_handle=None,
        allowed_apps=[],
    )
    assert resolved == "Calculator"
    assert launched_cmds == [["explorer.exe", "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]]

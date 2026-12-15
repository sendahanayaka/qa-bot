"""Tests for CLI-equivalent interactive approval in the FastAPI web backend."""

from __future__ import annotations

from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient

from qa_bot.ai.models import AllowedActionType, ProposedAction, TargetSpec
from qa_bot.config.settings import QABotConfig
from qa_bot.core.status import RunStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.sdk.models import RunExecutionResponse, SDKProgressEvent, TaskRequest
from qa_bot.web.app import create_app
from qa_bot.web.manager import ActiveExecution, ExecutionManager
from qa_bot.web.manager import ApprovalDecision


def _make_consequential_action() -> ProposedAction:
    return ProposedAction(
        action=AllowedActionType.CLICK,
        reasoning="Send the message",
        target=TargetSpec(selector="#send-btn", text="Send message", role="button"),
    )


def test_interactive_approval_approve_deny_timeout_and_duplicates(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    app = create_app(paths=paths, config=QABotConfig(data_dir=str(paths.base_dir)))
    manager: ExecutionManager = app.state.execution_manager
    client = TestClient(app)

    executed_flag = {"count": 0}

    def _fake_execute_task(self, req: TaskRequest, *, progress_callback=None, approval_callback=None, cancel_event=None):
        rid = "browser_appr_01"
        if progress_callback:
            progress_callback(SDKProgressEvent(run_id=rid, stage="initialization", event_type="run_started", message="Started"))
        approved = bool(approval_callback(_make_consequential_action(), "Matched consequential operation keyword 'Send message'."))
        if approved:
            executed_flag["count"] += 1
        return RunExecutionResponse(
            run_id=rid,
            mode="task_browser",
            status=RunStatus.COMPLETED.value if approved else RunStatus.FAILED.value,
            summary="Executed" if approved else "Denied",
        )

    monkeypatch.setattr("qa_bot.sdk.client.QABotClient.execute_task", _fake_execute_task)

    # 1 & 2. Consequential action pauses -> GET pending -> Approve -> executes once
    start_res = client.post(
        "/api/runs/start",
        json={"mode": "guided", "url": "https://example.com", "goal": "Send message", "approve_consequential": False},
    )
    assert start_res.status_code == 200
    rid = start_res.json()["run_id"]

    # Wait briefly for approval_required to become pending (with NO WebSocket connected -> tests #8 too!)
    pending = None
    for _ in range(30):
        pending = client.get(f"/api/runs/{rid}/approval").json()["pending_approval"]
        if pending:
            break
        time.sleep(0.05)
    assert pending is not None
    assert pending["action"] == "click"
    assert "Send message" in pending["target"]

    # 6. Invalid approval_id rejected (400)
    bad_id = client.post(
        f"/api/runs/{rid}/approval",
        json={"approval_id": "appr_wrong", "decision": "approve"},
    )
    assert bad_id.status_code == 400

    # Approve valid request
    ok_res = client.post(
        f"/api/runs/{rid}/approval",
        json={"approval_id": pending["approval_id"], "decision": "approve"},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["approved"] is True

    # 5. Duplicate approval request rejected (409)
    dup_res = client.post(
        f"/api/runs/{rid}/approval",
        json={"approval_id": pending["approval_id"], "decision": "approve"},
    )
    assert dup_res.status_code == 409

    for _ in range(30):
        if manager.is_terminal(rid):
            break
        time.sleep(0.05)
    assert executed_flag["count"] == 1
    assert manager.get_events(rid)[-1]["status"] == "completed"

    # 7. Completed run rejects approval decision (409)
    comp_res = client.post(
        f"/api/runs/{rid}/approval",
        json={"approval_id": pending["approval_id"], "decision": "deny"},
    )
    assert comp_res.status_code == 409


def test_interactive_approval_deny_never_executes_and_timeout_denies(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths(base_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_directories()
    app = create_app(paths=paths, config=QABotConfig(data_dir=str(paths.base_dir)))
    manager: ExecutionManager = app.state.execution_manager
    manager.approval_timeout_seconds = 0.4
    client = TestClient(app)

    executed_flag = {"count": 0}

    def _fake_execute_task(self, req: TaskRequest, *, progress_callback=None, approval_callback=None, cancel_event=None):
        rid = f"browser_appr_dt_{time.monotonic_ns()}"
        if progress_callback:
            progress_callback(SDKProgressEvent(run_id=rid, stage="initialization", event_type="run_started", message="Started"))
        approved = True if approval_callback is None else bool(approval_callback(_make_consequential_action(), "Send message"))
        if approved:
            executed_flag["count"] += 1
        return RunExecutionResponse(
            run_id=rid,
            mode="task_browser",
            status=RunStatus.COMPLETED.value if approved else RunStatus.FAILED.value,
        )

    monkeypatch.setattr("qa_bot.sdk.client.QABotClient.execute_task", _fake_execute_task)

    # 3. Denied action never executes
    r1 = client.post(
        "/api/runs/start",
        json={"mode": "guided", "url": "https://example.com", "goal": "Send", "approve_consequential": False},
    ).json()["run_id"]
    pending = None
    for _ in range(20):
        pending = client.get(f"/api/runs/{r1}/approval").json()["pending_approval"]
        if pending:
            break
        time.sleep(0.03)
    assert pending is not None
    deny = client.post(f"/api/runs/{r1}/approval", json={"approval_id": pending["approval_id"], "decision": "deny"})
    assert deny.status_code == 200
    assert deny.json()["approved"] is False
    for _ in range(20):
        if manager.is_terminal(r1):
            break
        time.sleep(0.03)
    assert executed_flag["count"] == 0
    assert manager.get_events(r1)[-1]["status"] == "failed"

    # 4. Timeout safely denies
    r2 = client.post(
        "/api/runs/start",
        json={"mode": "guided", "url": "https://example.com", "goal": "Send", "approve_consequential": False},
    ).json()["run_id"]
    for _ in range(30):
        if manager.is_terminal(r2):
            break
        time.sleep(0.05)
    assert executed_flag["count"] == 0
    assert any(e.get("event_type") == "approval_resolved" and e.get("timed_out") is True for e in manager.get_events(r2))
    assert manager.get_events(r2)[-1]["status"] == "failed"

    # Explicit pre-approval (approve_consequential=True) passes without pausing.
    r3 = client.post(
        "/api/runs/start",
        json={"mode": "guided", "url": "https://example.com", "goal": "Send", "approve_consequential": True},
    ).json()["run_id"]
    for _ in range(20):
        if manager.is_terminal(r3):
            break
        time.sleep(0.03)
    assert executed_flag["count"] == 1


def test_approval_callback_preserves_decision_and_timeout_reason(tmp_path: Path):
    manager = ExecutionManager(paths=AppPaths(base_dir=tmp_path / "data"), approval_timeout_seconds=1)
    from qa_bot.core.cancellation import RunCancellation
    exe = ActiveExecution(mode="task_browser", cancel_event=RunCancellation())
    exe.run_id = "approval_decision_test"
    exe.status = "running"
    callback = manager._make_approval_callback(exe)
    result = []
    worker = threading.Thread(target=lambda: result.append(callback(_make_consequential_action(), "Sensitive action")))
    worker.start()
    try:
        for _ in range(50):
            with exe.lock:
                pending = exe.pending_approval
            if pending:
                break
            time.sleep(0.01)
        assert pending is not None
        assert exe.status == "awaiting_approval"
        with exe.lock:
            pending.resolved = True
            pending.approved = True
            pending.decided_at = "2026-12-15T00:00:00Z"
            pending.decision_event.set()
    finally:
        worker.join(timeout=3)
    assert isinstance(result[0], ApprovalDecision)
    assert result[0].status == "approved"
    assert bool(result[0]) is True
    assert exe.status == "running"

    result.clear()
    worker = threading.Thread(target=lambda: result.append(callback(_make_consequential_action(), "Sensitive action")))
    worker.start()
    worker.join(timeout=3)
    assert result[0].status == "timed_out"
    assert bool(result[0]) is False


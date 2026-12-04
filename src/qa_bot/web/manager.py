"""Background execution lifecycle manager and live WebSocket event broadcaster."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set
import uuid

from qa_bot.config.loader import load_config
from qa_bot.config.settings import QABotConfig
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import sanitize_text
from qa_bot.sdk.client import QABotClient, SDKValidationError
from qa_bot.sdk.models import SDKProgressEvent, ScanRequest, TaskRequest, WorkflowReplayRequest

TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled", "interrupted", "timed_out")


class PendingApproval:
    """Thread-safe pending approval request awaiting user decision from the frontend."""

    def __init__(
        self,
        *,
        run_id: str,
        action: str,
        target: str,
        reasoning: str,
        reason: str,
    ) -> None:
        self.approval_id = f"appr_{uuid.uuid4().hex[:10]}"
        self.run_id = run_id
        self.action = action
        self.target = sanitize_text(target)
        self.reasoning = sanitize_text(reasoning)
        self.reason = sanitize_text(reason)
        self.requested_at = datetime.now(timezone.utc).isoformat()
        self.decision_event = threading.Event()
        self.approved: Optional[bool] = None
        self.timed_out: bool = False
        self.decided_at: Optional[str] = None
        self.resolved: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "action": self.action,
            "target": self.target,
            "reasoning": self.reasoning,
            "reason": self.reason,
            "requested_at": self.requested_at,
        }


class ActiveExecution:
    """Tracks a single in-flight or recently completed execution in memory."""

    def __init__(self, mode: str, cancel_event: threading.Event) -> None:
        self.run_id: Optional[str] = None
        self.mode = mode
        self.status = "starting"
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.ended_at: Optional[str] = None
        self.cancel_event = cancel_event
        self.events: List[Dict[str, Any]] = []
        self.error: Optional[str] = None
        self.ready_event = threading.Event()
        self.initialized: bool = False
        self.lock = threading.Lock()
        self.pending_approval: Optional[PendingApproval] = None


class ExecutionManager:
    """Manages background QA Bot runs and fans out live events to WebSocket subscribers."""

    def __init__(
        self,
        paths: Optional[AppPaths] = None,
        config: Optional[QABotConfig] = None,
        approval_timeout_seconds: float = 60.0,
        startup_timeout_seconds: float = 15.0,
    ) -> None:
        self.config = config or load_config()[0]
        self.paths = paths or AppPaths(base_dir=self.config.data_dir)
        self.paths.ensure_directories()
        self.approval_timeout_seconds = max(1.0, float(approval_timeout_seconds))
        self.startup_timeout_seconds = max(0.1, float(startup_timeout_seconds))
        self._lock = threading.Lock()
        self._executions: Dict[str, ActiveExecution] = {}
        self._subscribers: Dict[str, Set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[Dict[str, Any]]]]] = {}

    def _client(self) -> QABotClient:
        return QABotClient(config=load_config()[0], paths=self.paths)

    def _publish(self, run_id: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers.get(run_id, set()))
        for loop, queue in subs:
            if not loop.is_closed():
                def _enqueue(q: asyncio.Queue[Dict[str, Any]] = queue, item: Dict[str, Any] = payload) -> None:
                    if q.full():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        q.put_nowait(item)
                    except asyncio.QueueFull:
                        pass

                loop.call_soon_threadsafe(_enqueue)

    def is_terminal(self, run_id: str) -> bool:
        with self._lock:
            exe = self._executions.get(run_id)
            if not exe:
                return False
            return exe.status in TERMINAL_RUN_STATUSES

    def subscribe(self, run_id: str, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[Dict[str, Any]]:
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.setdefault(run_id, set()).add((loop, queue))
            exe = self._executions.get(run_id)
            snapshot = list(exe.events) if exe else []
        for item in snapshot:
            queue.put_nowait(item)
        return queue

    def unsubscribe(self, run_id: str, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[Dict[str, Any]]) -> None:
        with self._lock:
            subs = self._subscribers.get(run_id)
            if subs:
                subs.discard((loop, queue))
                if not subs:
                    self._subscribers.pop(run_id, None)

    def list_active(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = []
            for rid, exe in self._executions.items():
                if exe.status in ("starting", "running"):
                    out.append(
                        {
                            "run_id": rid,
                            "mode": exe.mode,
                            "status": exe.status,
                            "started_at": exe.started_at,
                        }
                    )
            return out

    def get_events(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            exe = self._executions.get(run_id)
            return list(exe.events) if exe else []

    def get_pending_approval(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            exe = self._executions.get(run_id)
        if not exe:
            return None
        with exe.lock:
            if exe.status in TERMINAL_RUN_STATUSES or not exe.pending_approval or exe.pending_approval.resolved:
                return None
            return exe.pending_approval.to_public_dict()

    def resolve_approval(self, run_id: str, approval_id: str, approve: bool) -> Dict[str, Any]:
        with self._lock:
            exe = self._executions.get(run_id)
        if not exe:
            raise LookupError(f"Execution '{run_id}' not found.")

        with exe.lock:
            if exe.status in TERMINAL_RUN_STATUSES:
                raise RuntimeError(f"Run '{run_id}' is already {exe.status}; approval decisions are closed.")
            pending = exe.pending_approval
            if not pending or pending.resolved:
                raise RuntimeError(f"No pending approval request for run '{run_id}'.")
            if pending.approval_id != approval_id:
                raise ValueError(f"Invalid or mismatched approval_id '{approval_id}'.")

            pending.resolved = True
            pending.approved = bool(approve)
            pending.decided_at = datetime.now(timezone.utc).isoformat()
            pending.decision_event.set()
            return {
                "run_id": run_id,
                "approval_id": approval_id,
                "decision": "approve" if approve else "deny",
                "approved": pending.approved,
                "decided_at": pending.decided_at,
            }

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            exe = self._executions.get(run_id)
        if not exe:
            return False
        exe.cancel_event.set()
        with exe.lock:
            exe.status = "cancelled"
            if exe.pending_approval and not exe.pending_approval.resolved:
                exe.pending_approval.resolved = True
                exe.pending_approval.approved = False
                exe.pending_approval.decided_at = datetime.now(timezone.utc).isoformat()
                exe.pending_approval.decision_event.set()
        self._publish(
            run_id,
            {
                "run_id": run_id,
                "event_type": "run_cancelled",
                "stage": "completion",
                "status": "cancelled",
                "message": "Cancellation requested by user.",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        return True

    def _make_approval_callback(self, exe: ActiveExecution) -> Callable[[Any, str], bool]:
        """Create a thread-blocking approval callback synced with frontend WebSocket & REST API."""

        def _approval_cb(action_obj: Any, reason: str) -> bool:
            rid = exe.run_id or ""
            if exe.cancel_event.is_set() or exe.status in TERMINAL_RUN_STATUSES:
                return False

            act_raw = getattr(action_obj, "action", "action")
            act_name = act_raw.value if hasattr(act_raw, "value") else str(act_raw)
            tgt = getattr(action_obj, "target", None)
            target_desc = tgt.describe() if tgt and hasattr(tgt, "describe") else (getattr(action_obj, "url", None) or "")
            reasoning = str(getattr(action_obj, "reasoning", "") or "")

            pending = PendingApproval(
                run_id=rid,
                action=act_name,
                target=str(target_desc),
                reasoning=reasoning,
                reason=reason,
            )

            with exe.lock:
                exe.pending_approval = pending

            req_evt = {
                "run_id": rid,
                "event_type": "approval_required",
                "stage": "approval",
                "approval": pending.to_public_dict(),
                "message": f"Approval required for '{pending.action}' on '{pending.target}': {pending.reason}",
                "timestamp": pending.requested_at,
            }
            with exe.lock:
                exe.events.append(req_evt)
            if rid:
                self._publish(rid, req_evt)

            deadline = time.monotonic() + self.approval_timeout_seconds
            while not pending.decision_event.wait(timeout=0.2):
                if exe.cancel_event.is_set() or time.monotonic() >= deadline:
                    break

            with exe.lock:
                if not pending.resolved:
                    pending.resolved = True
                    pending.approved = False
                    pending.timed_out = not exe.cancel_event.is_set()
                    pending.decided_at = datetime.now(timezone.utc).isoformat()
                exe.pending_approval = None
                approved = bool(pending.approved)
                timed_out = pending.timed_out
                decided_at = pending.decided_at

            status_label = "approved" if approved else ("timed out" if timed_out else "denied")
            res_evt = {
                "run_id": rid,
                "event_type": "approval_resolved",
                "stage": "approval",
                "approval_id": pending.approval_id,
                "approved": approved,
                "timed_out": timed_out,
                "decided_at": decided_at,
                "message": f"Approval {status_label} for '{pending.action}' on '{pending.target}'.",
                "timestamp": decided_at,
            }
            with exe.lock:
                exe.events.append(res_evt)
            if rid:
                self._publish(rid, res_evt)

            return approved

        return _approval_cb

    def start_execution(self, mode: str, runner_fn: Any) -> str:
        """Launch a QA Bot execution in a background thread and return its real run_id."""
        cancel_event = threading.Event()
        exe = ActiveExecution(mode=mode, cancel_event=cancel_event)
        approval_cb = self._make_approval_callback(exe)

        def _on_progress(evt: SDKProgressEvent) -> None:
            rid = evt.run_id
            if not exe.run_id and rid:
                exe.run_id = rid
                exe.initialized = True
                exe.status = "running"
                with self._lock:
                    self._executions[rid] = exe
                exe.ready_event.set()

            evt_ts = getattr(evt, "timestamp", None)
            msg = {
                "run_id": rid,
                "stage": evt.stage,
                "event_type": evt.event_type,
                "message": sanitize_text(evt.message),
                "step_id": evt.step_id,
                "progress": evt.progress,
                "total": evt.total,
                "timestamp": evt_ts.isoformat() if evt_ts else datetime.now(timezone.utc).isoformat(),
            }
            with exe.lock:
                exe.events.append(msg)
                if len(exe.events) > 500:
                    exe.events = exe.events[-500:]
            if rid:
                self._publish(rid, msg)

        def _worker() -> None:
            try:
                client = self._client()
                res = runner_fn(client, _on_progress, approval_cb, cancel_event)
                rid = res.run_id
                if not exe.run_id:
                    exe.run_id = rid
                    exe.initialized = True
                    with self._lock:
                        self._executions[rid] = exe
                    exe.ready_event.set()
                exe.status = res.status
                exe.ended_at = datetime.now(timezone.utc).isoformat()
                self._publish(
                    rid,
                    {
                        "run_id": rid,
                        "event_type": "execution_finished",
                        "stage": "completion",
                        "status": res.status,
                        "message": sanitize_text(res.summary or f"Run finished with status {res.status}"),
                        "timestamp": exe.ended_at,
                    },
                )
            except SDKValidationError as exc:
                exe.error = str(exc)
                exe.status = "failed"
                exe.ready_event.set()
            except Exception as exc:
                exe.error = sanitize_text(str(exc))
                exe.status = "failed"
                exe.ended_at = datetime.now(timezone.utc).isoformat()
                exe.ready_event.set()
                if exe.run_id:
                    self._publish(
                        exe.run_id,
                        {
                            "run_id": exe.run_id,
                            "event_type": "run_failed",
                            "stage": "completion",
                            "status": "failed",
                            "message": exe.error,
                            "timestamp": exe.ended_at,
                        },
                    )

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        # Wait for genuine engine initialization or startup error
        exe.ready_event.wait(timeout=self.startup_timeout_seconds)
        if exe.error and not exe.initialized:
            raise ValueError(exe.error)
        if not exe.initialized or not exe.run_id:
            cancel_event.set()
            exe.status = "failed"
            raise RuntimeError("Execution did not initialize within startup window.")
        return exe.run_id

    def start_task(self, req: TaskRequest) -> str:
        def _run(client: QABotClient, cb: Any, appr_cb: Any, cancel_ev: threading.Event) -> Any:
            kwargs: Dict[str, Any] = {
                "progress_callback": cb,
                "approval_callback": None if req.approve_consequential else appr_cb,
            }
            if "cancel_event" in inspect.signature(client.execute_task).parameters:
                kwargs["cancel_event"] = cancel_ev
            return client.execute_task(req, **kwargs)

        return self.start_execution(mode=f"task_{req.mode}", runner_fn=_run)

    def start_scan(self, req: ScanRequest) -> str:
        return self.start_execution(
            mode="autonomous_scan",
            runner_fn=lambda client, cb, _appr_cb, _cancel_ev: client.scan(req, progress_callback=cb),
        )

    def start_replay(self, req: WorkflowReplayRequest) -> str:
        return self.start_execution(
            mode="workflow_replay",
            runner_fn=lambda client, cb, appr_cb, _cancel_ev: client.replay_workflow(
                req,
                progress_callback=cb,
                approval_callback=None if req.approve_consequential else appr_cb,
            ),
        )

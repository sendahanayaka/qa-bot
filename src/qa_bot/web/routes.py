"""FastAPI routes delegating to existing QA Bot services."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.browser.discovery import detect_installed_browsers
from qa_bot.config.loader import load_config
from qa_bot.desktop.platform import check_windows_support
from qa_bot.history.analytics import compute_analytics
from qa_bot.history.db import HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text
from qa_bot.scan.models import CrawlScope
from qa_bot.scan.url_utils import normalize_url, validate_crawl_target
from qa_bot.sdk.models import ScanRequest, TaskRequest, WorkflowReplayRequest
from qa_bot.web.auth import require_api_auth, verify_ws_auth
from qa_bot.web.issues import extract_issues_from_run
from qa_bot.web.manager import TERMINAL_RUN_STATUSES, ExecutionManager
from qa_bot.workflows.store import WorkflowStore, validate_workflow_and_params


class StartRunPayload(BaseModel):
    testing_type: str = Field(default="browser", pattern="^(browser|desktop)$")
    mode: str = Field(..., pattern="^(guided|scan|desktop)$")
    url: Optional[str] = None
    goal: Optional[str] = None
    application: Optional[str] = None
    window_handle: Optional[int] = None
    browser_channel: str = "chrome"
    headless: bool = False
    desktop_backend: str = Field(default="uia", pattern="^(uia|win32)$")
    ocr_enabled: Optional[bool] = None
    max_pages: int = Field(default=10, ge=1, le=200)
    max_depth: int = Field(default=2, ge=0, le=10)
    max_steps: int = Field(default=25, ge=1, le=100)
    timeout_seconds: int = Field(default=180, ge=5, le=600)
    allow_local: bool = False
    use_ai: bool = True
    approve_consequential: bool = False


class ValidateWorkflowPayload(BaseModel):
    parameters: Dict[str, Any] = Field(default_factory=dict)


class ReplayWorkflowPayload(BaseModel):
    parameters: Dict[str, Any] = Field(default_factory=dict)
    approve_consequential: bool = False
    allow_local: bool = False


class SettingsUpdatePayload(BaseModel):
    browser_channel: Optional[str] = None
    headless: Optional[bool] = None
    default_timeout_seconds: Optional[int] = Field(default=None, ge=5, le=300)
    generate_html: Optional[bool] = None
    generate_json: Optional[bool] = None
    generate_csv: Optional[bool] = None
    openrouter_model: Optional[str] = None


class ApprovalDecisionPayload(BaseModel):
    approval_id: str = Field(..., min_length=1, max_length=64)
    decision: str = Field(..., pattern="^(approve|deny)$")


def _load_run_json(paths: AppPaths, run_id: str) -> Dict[str, Any]:
    try:
        run_dir = paths.resolve_run_dir_safe(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    for candidate in (
        run_dir / "run.json",
        run_dir / "reports" / "report.json",
        run_dir / "run_result.json",
    ):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return {}


def _classify_screenshot(label: str) -> Optional[str]:
    low = (label or "").lower()
    if "baseline" in low:
        return "baseline"
    if "diff" in low:
        return "visual_diff"
    if "fail" in low or "error" in low:
        return "failure"
    if "final" in low:
        return "final"
    if "initial" in low or "navigation" in low:
        return "initial"
    if "step" in low or "before" in low or "after" in low:
        return "step"
    return None


def _build_screenshot_items(paths: AppPaths, run_id: str, run_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    shots = run_data.get("screenshots") or []
    steps_by_id = {s.get("step_id"): s for s in (run_data.get("steps") or []) if isinstance(s, dict)}
    items: List[Dict[str, Any]] = []
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        rel = str(sh.get("file_path") or "")
        fname = Path(rel).name
        if not fname:
            continue
        step = steps_by_id.get(sh.get("step_id"))
        label = str(sh.get("label") or "screenshot")
        items.append(
            {
                "screenshot_id": sh.get("screenshot_id", fname),
                "run_id": run_id,
                "step_id": sh.get("step_id"),
                "event_id": sh.get("event_id"),
                "label": label,
                "category": _classify_screenshot(label),
                "file_name": fname,
                "image_url": f"/api/screenshots/{run_id}/{fname}",
                "download_url": f"/api/screenshots/{run_id}/{fname}?download=1",
                "full_page": bool(sh.get("full_page", False)),
                "byte_size": int(sh.get("byte_size") or 0),
                "captured_at": str(sh.get("captured_at") or ""),
                "page_url": sh.get("page_url"),
                "related_error": sanitize_text(str(step.get("error_message"))) if step and step.get("error_message") else None,
                "related_step_action": step.get("action") if step else None,
            }
        )
    return items


def _row_to_summary(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "run_id": row["run_id"],
        "status": row.get("status", "unknown"),
        "execution_mode": row.get("execution_mode", "unknown"),
        "target_url": row.get("target_url"),
        "target_app": row.get("target_app"),
        "task_goal": sanitize_text(str(row["task_goal"])) if row.get("task_goal") else None,
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "duration_ms": row.get("duration_ms"),
        "total_steps": int(row.get("total_steps") or 0),
        "passed_steps": int(row.get("completed_steps") or 0),
        "failed_steps": int(row.get("failed_steps") or 0),
        "verified_steps": int(row.get("verified_steps") or 0),
        "uncertain_steps": int(row.get("uncertain_steps") or 0),
        "primary_engine": row.get("primary_engine") or "none",
        "error_summary": sanitize_text(str(row["error_summary"])) if row.get("error_summary") else None,
    }


def create_router(manager: ExecutionManager) -> APIRouter:
    router = APIRouter()
    paths = manager.paths

    def _store() -> HistoryStore:
        st = HistoryStore(paths.history_db_path)
        st.initialize()
        return st

    @router.get("/api/overview")
    def get_overview() -> Dict[str, Any]:
        store = _store()
        analytics = compute_analytics(store)
        runs = store.list_runs(limit=25)
        recent_summaries = [_row_to_summary(r) for r in runs[:8]]

        trends_map: Dict[str, Dict[str, int]] = {}
        recent_errors: List[Dict[str, Any]] = []
        recent_issues: List[Dict[str, Any]] = []

        for r in runs:
            day = str(r.get("started_at") or "")[:10] or "unknown"
            bucket = trends_map.setdefault(day, {"passed": 0, "failed": 0, "total": 0})
            bucket["total"] += 1
            if r.get("status") == "completed":
                bucket["passed"] += 1
            elif r.get("status") in ("failed", "timed_out"):
                bucket["failed"] += 1

            if r.get("error_summary") and len(recent_errors) < 8:
                recent_errors.append(
                    {
                        "run_id": r["run_id"],
                        "timestamp": r.get("started_at"),
                        "error_type": "run_error",
                        "message": sanitize_text(str(r["error_summary"])),
                    }
                )

            if len(recent_issues) < 8:
                run_data = _load_run_json(paths, r["run_id"])
                if run_data:
                    recent_issues.extend(extract_issues_from_run(r["run_id"], run_data)[:3])

        trends = [
            {"date": d, **counts}
            for d, counts in sorted(trends_map.items())
            if d != "unknown"
        ][-14:]

        return {
            "total_executions": analytics["total_runs"],
            "successful_executions": analytics["completed_runs"],
            "failed_executions": analytics["failed_runs"],
            "success_rate_pct": analytics["success_rate_pct"],
            "recent_executions": recent_summaries,
            "trends": trends,
            "recent_errors": recent_errors,
            "recent_issues": recent_issues[:8],
        }

    @router.post("/api/runs/start", dependencies=[Depends(require_api_auth)])
    def start_run(payload: StartRunPayload) -> Dict[str, Any]:
        try:
            if payload.mode == "desktop" or payload.testing_type == "desktop":
                if not payload.goal or not payload.goal.strip():
                    raise HTTPException(status_code=400, detail="Windows Desktop Testing requires a testing goal.")
                app_target = (payload.application or "").strip() or None
                if not app_target and payload.window_handle is None:
                    raise HTTPException(
                        status_code=400,
                        detail="Windows Desktop Testing requires an application / launch instruction or window handle.",
                    )
                req_desktop = TaskRequest(
                    mode="desktop",
                    window_title=app_target,
                    window_handle=payload.window_handle,
                    goal=payload.goal.strip(),
                    max_steps=payload.max_steps,
                    timeout_seconds=payload.timeout_seconds,
                    desktop_backend=payload.desktop_backend,
                    ocr_enabled=payload.ocr_enabled,
                    approve_consequential=payload.approve_consequential,
                )
                run_id = manager.start_task(req_desktop)
            elif payload.mode == "guided":
                if not payload.url or not payload.url.strip():
                    raise HTTPException(status_code=400, detail="Browser Task-Guided Testing requires a target URL.")
                if not payload.goal or not payload.goal.strip():
                    raise HTTPException(status_code=400, detail="Task-Guided Testing requires a testing goal.")
                try:
                    validate_safe_url(payload.url, allow_local=payload.allow_local)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                req = TaskRequest(
                    mode="browser",
                    url=payload.url.strip(),
                    goal=payload.goal.strip(),
                    max_steps=payload.max_steps,
                    timeout_seconds=payload.timeout_seconds,
                    headless=payload.headless,
                    browser_channel=payload.browser_channel,
                    allow_local=payload.allow_local,
                    approve_consequential=payload.approve_consequential,
                )
                run_id = manager.start_task(req)
            else:
                if not payload.url or not payload.url.strip():
                    raise HTTPException(status_code=400, detail="Autonomous Scan requires a target URL.")
                norm = normalize_url(payload.url) or payload.url
                ok, reason = validate_crawl_target(
                    norm,
                    start_url=norm,
                    scope=CrawlScope.SAME_ORIGIN,
                    allow_local=payload.allow_local,
                )
                if not ok:
                    raise HTTPException(status_code=400, detail=reason)
                req_scan = ScanRequest(
                    url=norm,
                    max_pages=payload.max_pages,
                    max_depth=payload.max_depth,
                    headless=payload.headless,
                    allow_local=payload.allow_local,
                    use_ai=payload.use_ai,
                )
                run_id = manager.start_scan(req_scan)
            return {"run_id": run_id, "status": "running"}
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=sanitize_text(str(exc))) from exc

    @router.post("/api/runs/{run_id}/cancel", dependencies=[Depends(require_api_auth)])
    def cancel_run(run_id: str) -> Dict[str, Any]:
        cancelled = manager.cancel(run_id)
        return {"run_id": run_id, "cancelled": cancelled}

    @router.get("/api/runs/{run_id}/approval")
    def get_pending_approval(run_id: str) -> Dict[str, Any]:
        return {"run_id": run_id, "pending_approval": manager.get_pending_approval(run_id)}

    @router.post("/api/runs/{run_id}/approval", dependencies=[Depends(require_api_auth)])
    def submit_approval_decision(run_id: str, payload: ApprovalDecisionPayload) -> Dict[str, Any]:
        try:
            return manager.resolve_approval(
                run_id=run_id,
                approval_id=payload.approval_id,
                approve=(payload.decision == "approve"),
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/runs")
    def list_runs(
        search: Optional[str] = None,
        status_filter: Optional[str] = Query(default=None, alias="status"),
        mode: Optional[str] = None,
        limit: int = Query(default=20, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> Dict[str, Any]:
        store = _store()
        all_rows = store.list_runs(status=status_filter, execution_mode=mode, limit=500)
        if search:
            needle = search.lower()
            all_rows = [
                r
                for r in all_rows
                if needle in str(r.get("run_id", "")).lower()
                or needle in str(r.get("target_url", "")).lower()
                or needle in str(r.get("task_goal", "")).lower()
            ]
        total = len(all_rows)
        page = [_row_to_summary(r) for r in all_rows[offset : offset + limit]]
        return {"total": total, "items": page}

    @router.get("/api/runs/compare")
    def compare_runs(run_a: str, run_b: str) -> Dict[str, Any]:
        store = _store()
        try:
            return sanitize_dict(store.compare_runs(run_a, run_b))
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/api/runs/{run_id}")
    def get_run_detail(run_id: str) -> Dict[str, Any]:
        store = _store()
        db_data = store.get_run(run_id)
        file_data = _load_run_json(paths, run_id)
        execution = manager.get_execution(run_id)

        if not db_data and not file_data and execution is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")

        run_summary = (
            _row_to_summary(db_data["run"])
            if db_data and db_data.get("run")
            else {
                "run_id": run_id,
                "status": file_data.get("status", "unknown"),
                "execution_mode": file_data.get("execution_mode", "unknown"),
                "target_url": file_data.get("initial_url"),
                "started_at": file_data.get("started_at"),
                "ended_at": file_data.get("ended_at"),
                "duration_ms": file_data.get("duration_ms"),
                "total_steps": len(file_data.get("steps") or []),
                "passed_steps": 0,
                "failed_steps": 0,
                "verified_steps": 0,
                "uncertain_steps": 0,
                "primary_engine": "cdp_browser" if file_data.get("browser") else "none",
                "error_summary": file_data.get("error_summary"),
            }
        )

        steps = file_data.get("steps") or (db_data.get("steps") if db_data else []) or []
        events = file_data.get("events") or manager.get_events(run_id)
        if execution is not None:
            with execution.lock:
                run_summary["status"] = execution.status
                run_summary["started_at"] = run_summary["started_at"] or execution.started_at
                run_summary["ended_at"] = run_summary["ended_at"] or execution.ended_at
        screenshots = _build_screenshot_items(paths, run_id, file_data)
        issues = extract_issues_from_run(run_id, file_data or {"steps": steps, "events": events})
        warnings = [e for e in events if str(e.get("event_type")) == "warning_generated"]

        extra = file_data.get("model_extra") if isinstance(file_data.get("model_extra"), dict) else {}
        raw_diffs = file_data.get("visual_diffs") or extra.get("visual_diffs") or []
        visual_diffs = []
        if isinstance(raw_diffs, list):
            for d in raw_diffs:
                if isinstance(d, dict):
                    b_name = Path(str(d.get("baseline_path") or "")).name
                    c_name = Path(str(d.get("current_path") or "")).name
                    diff_name = Path(str(d.get("diff_path") or "")).name if d.get("diff_path") else None
                    visual_diffs.append(
                        {
                            **d,
                            "current_url": f"/api/screenshots/{run_id}/{c_name}" if c_name else None,
                            "diff_url": f"/api/screenshots/{run_id}/{diff_name}" if diff_name else None,
                            "baseline_url": f"/api/screenshots/{run_id}/{b_name}" if b_name else None,
                        }
                    )

        recommendations = []
        if issues:
            recommendations.append(
                {
                    "title": "Inspect failed or uncertain steps with screenshot evidence",
                    "suggestion": "Verify whether target selectors changed or the page failed to render before classifying automation errors as application defects.",
                    "is_ai_suggestion": False,
                }
            )

        html_report = paths.get_run_report_html_path(run_id)
        json_report = paths.get_run_report_json_path(run_id)

        return sanitize_dict(
            {
                "run": run_summary,
                "steps": steps,
                "events": events,
                "screenshots": screenshots,
                "issues": issues,
                "warnings": warnings,
                "visual_diffs": visual_diffs,
                "recommendations": recommendations,
                "has_html_report": html_report.is_file(),
                "has_json_report": json_report.is_file(),
            }
        )

    @router.get("/api/runs/{run_id}/issues")
    def get_run_issues(run_id: str) -> Dict[str, Any]:
        file_data = _load_run_json(paths, run_id)
        if not file_data:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")
        return {"items": extract_issues_from_run(run_id, file_data)}

    @router.get("/api/runs/{run_id}/report/{fmt}")
    def download_report(run_id: str, fmt: str) -> FileResponse:
        try:
            paths.resolve_run_dir_safe(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if fmt == "html":
            target = paths.get_run_report_html_path(run_id)
            media = "text/html"
        elif fmt == "json":
            target = paths.get_run_report_json_path(run_id)
            media = "application/json"
        else:
            raise HTTPException(status_code=400, detail="Unsupported report format.")

        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"{fmt.upper()} report not found for run '{run_id}'.")
        return FileResponse(path=target, media_type=media, filename=f"{run_id}_report.{fmt}")

    @router.get("/api/screenshots")
    def list_screenshots(
        run_id: Optional[str] = None,
        category: Optional[str] = None,
        date: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        store = _store()
        if run_id:
            run_ids = [run_id]
        else:
            run_ids = [r["run_id"] for r in store.list_runs(limit=100)]

        items: List[Dict[str, Any]] = []
        for rid in run_ids:
            run_data = _load_run_json(paths, rid)
            if not run_data:
                continue
            for item in _build_screenshot_items(paths, rid, run_data):
                if category and item.get("category") != category:
                    continue
                if date and not str(item.get("captured_at", "")).startswith(date):
                    continue
                if search:
                    needle = search.lower()
                    hay = f"{item['run_id']} {item['label']} {item.get('page_url', '')} {item.get('related_error', '')}".lower()
                    if needle not in hay:
                        continue
                items.append(item)

        items.sort(key=lambda x: x.get("captured_at", ""), reverse=True)
        return {"items": items[:200]}

    @router.get("/api/screenshots/{run_id}/{filename}")
    def get_screenshot_file(run_id: str, filename: str, download: int = 0) -> FileResponse:
        if "/" in filename or "\\" in filename or ".." in filename or "\x00" in filename:
            raise HTTPException(status_code=400, detail="Invalid screenshot filename.")
        try:
            shots_dir = paths.get_run_screenshots_dir(run_id).resolve()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        target = (shots_dir / filename).resolve()
        if not target.is_relative_to(shots_dir) or not target.is_file():
            raise HTTPException(status_code=404, detail="Screenshot not found.")

        if download:
            return FileResponse(path=target, media_type="application/octet-stream", filename=filename)
        return FileResponse(path=target, media_type="image/png")

    @router.get("/api/workflows")
    def list_workflows() -> Dict[str, Any]:
        wf_store = WorkflowStore(paths.workflows_dir)
        items = []
        for wf in wf_store.list_workflows():
            items.append(
                {
                    "workflow_id": wf.workflow_id,
                    "name": wf.name,
                    "description": wf.description,
                    "version": wf.version,
                    "target_mode": wf.target_mode.value,
                    "step_count": len(wf.steps),
                    "parameters": {k: v.model_dump() for k, v in wf.parameters.items()},
                }
            )
        return {"items": items}

    @router.get("/api/workflows/{workflow_id}")
    def get_workflow(workflow_id: str) -> Dict[str, Any]:
        wf_store = WorkflowStore(paths.workflows_dir)
        try:
            wf = wf_store.load(workflow_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "workflow_id": wf.workflow_id,
            "name": wf.name,
            "description": wf.description,
            "version": wf.version,
            "target_mode": wf.target_mode.value,
            "step_count": len(wf.steps),
            "parameters": {k: v.model_dump() for k, v in wf.parameters.items()},
            "steps": [s.model_dump(mode="json") for s in wf.steps],
        }

    @router.post("/api/workflows/{workflow_id}/validate")
    def validate_workflow_endpoint(workflow_id: str, payload: ValidateWorkflowPayload) -> Dict[str, Any]:
        wf_store = WorkflowStore(paths.workflows_dir)
        try:
            wf = wf_store.load(workflow_id)
            validate_workflow_and_params(wf, payload.parameters)
            return {"valid": True, "errors": []}
        except Exception as exc:
            return {"valid": False, "errors": [str(exc)]}

    @router.post("/api/workflows/{workflow_id}/replay", dependencies=[Depends(require_api_auth)])
    def replay_workflow_endpoint(workflow_id: str, payload: ReplayWorkflowPayload) -> Dict[str, Any]:
        try:
            req = WorkflowReplayRequest(
                workflow_id=workflow_id,
                params=payload.parameters,
                approve_consequential=payload.approve_consequential,
                allow_local=payload.allow_local,
            )
            run_id = manager.start_replay(req)
            return {"run_id": run_id, "status": "running"}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=sanitize_text(str(exc))) from exc

    @router.get("/api/analytics")
    def get_analytics(
        status_filter: Optional[str] = Query(default=None, alias="status"),
        mode: Optional[str] = None,
        engine: Optional[str] = None,
    ) -> Dict[str, Any]:
        store = _store()
        data = compute_analytics(store, status=status_filter, execution_mode=mode, engine=engine)
        runs = store.list_runs(status=status_filter, execution_mode=mode, limit=200)
        trends_map: Dict[str, Dict[str, int]] = {}
        for r in runs:
            day = str(r.get("started_at") or "")[:10]
            if not day:
                continue
            b = trends_map.setdefault(day, {"passed": 0, "failed": 0, "total": 0})
            b["total"] += 1
            if r.get("status") == "completed":
                b["passed"] += 1
            elif r.get("status") in ("failed", "timed_out"):
                b["failed"] += 1

        data["trends"] = [{"date": d, **c} for d, c in sorted(trends_map.items())][-30:]
        data["severity_distribution"] = {
            "Critical": 0,
            "High": data["failure_categories"].get("verification_failed", 0) + data["failure_categories"].get("navigation_error", 0),
            "Medium": data["failure_categories"].get("target_not_found", 0) + data["failure_categories"].get("verification_uncertain", 0),
            "Low": 0,
            "Informational": 0,
        }
        return data

    @router.get("/api/environment")
    def get_environment() -> Dict[str, Any]:
        cfg, _ = load_config()
        browsers = [
            {
                "channel": b.channel,
                "executable_path": None,  # Do not expose full local filesystem path
                "available": True,
            }
            for b in detect_installed_browsers()
        ]
        try:
            check_windows_support(require_pywinauto=True)
            desktop_ok = True
        except Exception:
            desktop_ok = False
        return {
            "platform": sys.platform,
            "python_version": sys.version.split()[0],
            "browsers": browsers,
            "desktop_supported": desktop_ok,
            "desktop_backend": cfg.desktop.backend,
            "ocr_enabled": cfg.desktop.ocr_enabled,
            "active_executions": manager.list_active(),
        }

    @router.get("/api/settings", dependencies=[Depends(require_api_auth)])
    def get_settings() -> Dict[str, Any]:
        cfg, _ = load_config()
        key = cfg.ai.openrouter_api_key
        masked = f"***{key[-4:]}" if key and len(key) > 4 else ("***" if key else None)
        return {
            "browser_channel": cfg.browser.channel,
            "headless": cfg.browser.headless,
            "default_timeout_seconds": cfg.browser.default_timeout_seconds,
            "screenshot_auto_capture": True,
            "generate_html": cfg.reports.generate_html,
            "generate_json": cfg.reports.generate_json,
            "generate_csv": cfg.reports.generate_csv,
            "openrouter_model": cfg.ai.openrouter_model,
            "openrouter_base_url": cfg.ai.openrouter_base_url,
            "openrouter_api_key_configured": bool(key),
            "openrouter_api_key_masked": masked,
        }

    @router.put("/api/settings", dependencies=[Depends(require_api_auth)])
    def update_settings(payload: SettingsUpdatePayload) -> Dict[str, Any]:
        cfg, _ = load_config()
        cfg_file = paths.get_default_config_file()
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        updates = payload.model_dump(exclude_none=True)

        # Persist non-secret settings into JSON config alongside config.toml or config.json
        json_cfg_path = paths.config_dir / "config.json"
        existing: Dict[str, Any] = {}
        if json_cfg_path.is_file():
            try:
                existing = json.loads(json_cfg_path.read_text(encoding="utf-8"))
            except Exception:
                existing = {}

        browser_sec = dict(existing.get("browser") or {})
        reports_sec = dict(existing.get("reports") or {})
        ai_sec = dict(existing.get("ai") or {})

        if "browser_channel" in updates:
            browser_sec["channel"] = updates["browser_channel"]
        if "headless" in updates:
            browser_sec["headless"] = updates["headless"]
        if "default_timeout_seconds" in updates:
            browser_sec["default_timeout_seconds"] = updates["default_timeout_seconds"]
        if "generate_html" in updates:
            reports_sec["generate_html"] = updates["generate_html"]
        if "generate_json" in updates:
            reports_sec["generate_json"] = updates["generate_json"]
        if "generate_csv" in updates:
            reports_sec["generate_csv"] = updates["generate_csv"]
        if "openrouter_model" in updates:
            ai_sec["openrouter_model"] = updates["openrouter_model"]

        existing["browser"] = browser_sec
        existing["reports"] = reports_sec
        existing["ai"] = ai_sec
        json_cfg_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")

        return get_settings()

    @router.websocket("/ws/runs/{run_id}")
    async def ws_run_events(
        websocket: WebSocket, run_id: str, token: Optional[str] = None, after: int = Query(default=0, ge=0),
    ) -> None:
        if not await verify_ws_auth(websocket, token=token):
            return
        await websocket.accept()
        execution = manager.get_execution(run_id)
        if execution is None:
            def _read_persisted_run() -> Dict[str, Any]:
                detail = _store().get_run(run_id)
                return detail["run"] if detail else _load_run_json(paths, run_id)

            try:
                persisted = await asyncio.to_thread(_read_persisted_run)
            except HTTPException:
                await websocket.close(code=4404)
                return
            run_status = persisted.get("status")
            if run_status in TERMINAL_RUN_STATUSES:
                await websocket.send_json({
                    "run_id": run_id, "event_type": "execution_finished", "stage": "completion",
                    "status": run_status, "message": f"Run finished with status {run_status}",
                })
            await websocket.close(code=1000 if run_status in TERMINAL_RUN_STATUSES else 4404)
            return
        loop = asyncio.get_running_loop()
        changed = manager.subscribe(execution, loop)

        async def _drain_client() -> None:
            try:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
            except (WebSocketDisconnect, ConnectionResetError, RuntimeError, OSError):
                pass
            finally:
                changed.set()

        reader_task = asyncio.create_task(_drain_client())
        try:
            while not reader_task.done():
                changed.clear()
                events, run_status = manager.events_since(execution, after)
                if events and events[0]["sequence"] > after + 1:
                    await websocket.send_json({
                        "event_type": "event_history_gap", "run_id": run_id,
                        "message": "Earlier live events are no longer retained. Showing the available events.",
                    })
                for msg in events:
                    await websocket.send_json(msg)
                    after = msg["sequence"]
                if run_status in TERMINAL_RUN_STATUSES:
                    await websocket.close(code=1000)
                    break
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15.0)
                except asyncio.TimeoutError:
                    await websocket.send_json({"event_type": "heartbeat", "run_id": run_id})
        except (WebSocketDisconnect, ConnectionResetError, RuntimeError, OSError):
            pass
        finally:
            reader_task.cancel()
            try:
                await reader_task
            except asyncio.CancelledError:
                pass
            manager.unsubscribe(execution, loop, changed)

    return router

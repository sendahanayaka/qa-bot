"""Historical analytics computed directly from persisted SQLite execution history."""

from typing import Any, Dict, List, Optional

from qa_bot.history.db import HistoryStore


def compute_analytics(
    store: HistoryStore,
    *,
    status: Optional[str] = None,
    execution_mode: Optional[str] = None,
    engine: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute run, verification, duration, failure, engine, and replay analytics from SQLite."""
    query = "SELECT * FROM runs WHERE 1=1"
    params: List[Any] = []
    if status:
        query += " AND LOWER(status) = LOWER(?)"
        params.append(status)
    if execution_mode:
        query += " AND LOWER(execution_mode) = LOWER(?)"
        params.append(execution_mode)
    if engine:
        query += " AND run_id IN (SELECT DISTINCT run_id FROM steps WHERE LOWER(engine) = LOWER(?))"
        params.append(engine)

    with store._connect() as conn:
        run_rows = [dict(r) for r in conn.execute(query, params).fetchall()]
        run_ids = [r["run_id"] for r in run_rows]

        step_rows: List[Dict[str, Any]] = []
        if run_ids:
            placeholders = ",".join("?" for _ in run_ids)
            step_query = f"SELECT * FROM steps WHERE run_id IN ({placeholders})"
            step_params: List[Any] = list(run_ids)
            if engine:
                step_query += " AND LOWER(engine) = LOWER(?)"
                step_params.append(engine)
            step_rows = [dict(r) for r in conn.execute(step_query, step_params).fetchall()]

    total_runs = len(run_rows)
    completed_runs = sum(1 for r in run_rows if r["status"] == "completed")
    failed_runs = sum(1 for r in run_rows if r["status"] in ("failed", "timed_out"))
    interrupted_runs = sum(1 for r in run_rows if r["status"] in ("interrupted", "cancelled"))
    uncertain_runs = sum(1 for r in run_rows if (r.get("uncertain_steps") or 0) > 0)

    success_rate = round((completed_runs / total_runs) * 100.0, 2) if total_runs else 0.0
    failure_rate = round((failed_runs / total_runs) * 100.0, 2) if total_runs else 0.0

    durations = [float(r["duration_ms"]) for r in run_rows if r.get("duration_ms") is not None]
    total_duration_ms = round(sum(durations), 2)
    avg_duration_ms = round(total_duration_ms / len(durations), 2) if durations else 0.0

    total_retries = sum(int(r.get("retries_count") or 0) for r in run_rows)

    # Step-level verification, failure categories, and engine usage
    total_steps = len(step_rows)
    ver_counts = {"verified": 0, "failed": 0, "uncertain": 0, "not_verified": 0}
    failure_categories: Dict[str, int] = {}
    engine_usage: Dict[str, int] = {}

    for s in step_rows:
        vs = str(s.get("verification_status") or "not_verified")
        ver_counts[vs] = ver_counts.get(vs, 0) + 1
        if s.get("error_type"):
            et = str(s["error_type"])
            failure_categories[et] = failure_categories.get(et, 0) + 1
        eng = str(s.get("engine") or "none")
        engine_usage[eng] = engine_usage.get(eng, 0) + 1

    verified_coverage_pct = (
        round((ver_counts["verified"] / total_steps) * 100.0, 2) if total_steps else 0.0
    )

    replay_runs = [r for r in run_rows if r.get("execution_mode") == "workflow_replay"]
    replay_total = len(replay_runs)
    replay_completed = sum(1 for r in replay_runs if r["status"] == "completed")
    replay_success_rate = round((replay_completed / replay_total) * 100.0, 2) if replay_total else 0.0

    return {
        "filters": {
            "status": status,
            "execution_mode": execution_mode,
            "engine": engine,
        },
        "total_runs": total_runs,
        "completed_runs": completed_runs,
        "failed_runs": failed_runs,
        "interrupted_runs": interrupted_runs,
        "uncertain_runs": uncertain_runs,
        "success_rate_pct": success_rate,
        "failure_rate_pct": failure_rate,
        "total_duration_ms": total_duration_ms,
        "avg_duration_ms": avg_duration_ms,
        "total_retries": total_retries,
        "total_steps": total_steps,
        "verifications": ver_counts,
        "verification_coverage_pct": verified_coverage_pct,
        "failure_categories": dict(sorted(failure_categories.items(), key=lambda x: x[1], reverse=True)),
        "engine_usage": dict(sorted(engine_usage.items(), key=lambda x: x[1], reverse=True)),
        "workflow_replay": {
            "total_runs": replay_total,
            "completed_runs": replay_completed,
            "success_rate_pct": replay_success_rate,
        },
    }

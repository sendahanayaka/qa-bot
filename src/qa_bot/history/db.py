"""SQLite-based persistent execution history with schema versioning and sequential migrations."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from qa_bot.core.models import RunRecord
from qa_bot.core.status import EventType
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text


class HistoryDatabaseError(Exception):
    """Raised when persistent SQLite history operations fail."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migrate_v1(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            schema_version TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            duration_ms REAL,
            initial_url TEXT,
            final_url TEXT,
            browser_json TEXT,
            error_summary TEXT,
            total_steps INTEGER NOT NULL DEFAULT 0,
            completed_steps INTEGER NOT NULL DEFAULT 0,
            failed_steps INTEGER NOT NULL DEFAULT 0,
            skipped_steps INTEGER NOT NULL DEFAULT 0,
            verified_steps INTEGER NOT NULL DEFAULT 0,
            failed_verifications INTEGER NOT NULL DEFAULT 0,
            uncertain_steps INTEGER NOT NULL DEFAULT 0,
            not_verified_steps INTEGER NOT NULL DEFAULT 0,
            total_events INTEGER NOT NULL DEFAULT 0,
            total_screenshots INTEGER NOT NULL DEFAULT 0,
            warnings_count INTEGER NOT NULL DEFAULT 0,
            recoveries_count INTEGER NOT NULL DEFAULT 0,
            report_paths_json TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            step_index INTEGER NOT NULL,
            step_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT,
            page_url TEXT,
            status TEXT NOT NULL,
            verification_status TEXT NOT NULL,
            verification_evidence TEXT,
            duration_ms REAL,
            error_type TEXT,
            error_message TEXT,
            engine TEXT NOT NULL DEFAULT 'none',
            target_method TEXT,
            routing_reason TEXT
        );

        CREATE TABLE IF NOT EXISTS evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            screenshot_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            step_id TEXT,
            event_id TEXT,
            label TEXT NOT NULL,
            file_path TEXT NOT NULL,
            full_page INTEGER NOT NULL DEFAULT 0,
            byte_size INTEGER NOT NULL DEFAULT 0,
            captured_at TEXT NOT NULL,
            page_url TEXT
        );

        CREATE TABLE IF NOT EXISTS approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            step_id TEXT,
            action TEXT NOT NULL,
            target TEXT,
            reason TEXT,
            approved INTEGER NOT NULL,
            decided_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            step_id TEXT,
            message TEXT,
            payload_json TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
        CREATE INDEX IF NOT EXISTS idx_steps_run_id ON steps(run_id);
        CREATE INDEX IF NOT EXISTS idx_evidence_run_id ON evidence(run_id);
        CREATE INDEX IF NOT EXISTS idx_approvals_run_id ON approvals(run_id);
        CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id);
        """
    )


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """Add execution_mode, workflow_id, and retry tracking columns while preserving existing rows."""
    run_cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
    if "execution_mode" not in run_cols:
        conn.execute("ALTER TABLE runs ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'standard'")
    if "workflow_id" not in run_cols:
        conn.execute("ALTER TABLE runs ADD COLUMN workflow_id TEXT")
    if "retries_count" not in run_cols:
        conn.execute("ALTER TABLE runs ADD COLUMN retries_count INTEGER NOT NULL DEFAULT 0")

    step_cols = {row[1] for row in conn.execute("PRAGMA table_info(steps)").fetchall()}
    if "retries" not in step_cols:
        conn.execute("ALTER TABLE steps ADD COLUMN retries INTEGER NOT NULL DEFAULT 0")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_mode ON runs(execution_mode)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_workflow_id ON runs(workflow_id)")


_MIGRATIONS: List[Tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migrate_v1),
    (2, _migrate_v2),
]

LATEST_SCHEMA_VERSION = _MIGRATIONS[-1][0]


class HistoryStore:
    """Manages SQLite persistence, migrations, queries, and comparisons for QA Bot runs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            return conn
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to connect to history database '{self.db_path}': {exc}") from exc

    def initialize(self) -> int:
        """Create schema_migrations and apply any pending migrations sequentially."""
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    )
                    """
                )
                applied = {
                    int(row["version"])
                    for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
                }
                for version, migrate_fn in _MIGRATIONS:
                    if version not in applied:
                        migrate_fn(conn)
                        conn.execute(
                            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                            (version, _utc_now_iso()),
                        )
                conn.commit()
                return self.get_schema_version()
        except HistoryDatabaseError:
            raise
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Database migration failed: {exc}") from exc

    def get_schema_version(self) -> int:
        try:
            with self._connect() as conn:
                row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
                return int(row["v"]) if row else 0
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to query schema version: {exc}") from exc

    def save_run(self, record: RunRecord) -> None:
        """Persist or update a sanitized RunRecord and its steps, evidence, approvals, and events."""
        record.recalculate_metrics()
        metrics = record.summary_metrics
        ver = metrics.get("verifications", {})

        extra = record.model_extra or {}
        execution_mode = str(
            extra.get("execution_mode")
            or ("autonomous_scan" if record.scan_data else "standard")
        )
        workflow_id = extra.get("workflow_id")
        retries_count = int(extra.get("retries_count", metrics.get("recoveries_count", 0)))

        safe_browser = sanitize_dict(record.browser or {})
        safe_reports = sanitize_dict(record.report_paths or {})
        safe_error = sanitize_text(record.error_summary) if record.error_summary else None
        safe_init_url = sanitize_text(record.initial_url) if record.initial_url else None
        safe_final_url = sanitize_text(record.final_url) if record.final_url else None

        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, schema_version, status, started_at, ended_at, duration_ms,
                        initial_url, final_url, browser_json, error_summary,
                        total_steps, completed_steps, failed_steps, skipped_steps,
                        verified_steps, failed_verifications, uncertain_steps, not_verified_steps,
                        total_events, total_screenshots, warnings_count, recoveries_count,
                        report_paths_json, updated_at, execution_mode, workflow_id, retries_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        status=excluded.status,
                        ended_at=excluded.ended_at,
                        duration_ms=excluded.duration_ms,
                        initial_url=excluded.initial_url,
                        final_url=excluded.final_url,
                        browser_json=excluded.browser_json,
                        error_summary=excluded.error_summary,
                        total_steps=excluded.total_steps,
                        completed_steps=excluded.completed_steps,
                        failed_steps=excluded.failed_steps,
                        skipped_steps=excluded.skipped_steps,
                        verified_steps=excluded.verified_steps,
                        failed_verifications=excluded.failed_verifications,
                        uncertain_steps=excluded.uncertain_steps,
                        not_verified_steps=excluded.not_verified_steps,
                        total_events=excluded.total_events,
                        total_screenshots=excluded.total_screenshots,
                        warnings_count=excluded.warnings_count,
                        recoveries_count=excluded.recoveries_count,
                        report_paths_json=excluded.report_paths_json,
                        updated_at=excluded.updated_at,
                        execution_mode=excluded.execution_mode,
                        workflow_id=excluded.workflow_id,
                        retries_count=excluded.retries_count
                    """,
                    (
                        record.run_id,
                        record.schema_version,
                        record.status.value,
                        record.started_at.isoformat(),
                        record.ended_at.isoformat() if record.ended_at else None,
                        record.duration_ms,
                        safe_init_url,
                        safe_final_url,
                        json.dumps(safe_browser, ensure_ascii=False),
                        safe_error,
                        int(metrics.get("total_steps", 0)),
                        int(metrics.get("completed_steps", 0)),
                        int(metrics.get("failed_steps", 0)),
                        int(metrics.get("skipped_steps", 0)),
                        int(ver.get("verified", 0)),
                        int(ver.get("failed", 0)),
                        int(ver.get("uncertain", 0)),
                        int(ver.get("not_verified", 0)),
                        int(metrics.get("total_events", 0)),
                        int(metrics.get("total_screenshots", 0)),
                        int(metrics.get("warnings_count", 0)),
                        int(metrics.get("recoveries_count", 0)),
                        json.dumps(safe_reports, ensure_ascii=False),
                        _utc_now_iso(),
                        execution_mode,
                        str(workflow_id) if workflow_id else None,
                        retries_count,
                    ),
                )

                # Replace child rows atomically on upsert
                for tbl in ("steps", "evidence", "approvals", "events"):
                    conn.execute(f"DELETE FROM {tbl} WHERE run_id = ?", (record.run_id,))

                for idx, s in enumerate(record.steps, start=1):
                    s_extra = s.model_extra or {}
                    engine = str(s_extra.get("engine") or ("cdp_browser" if record.browser else "none"))
                    conn.execute(
                        """
                        INSERT INTO steps (
                            run_id, step_index, step_id, timestamp, action, target, page_url,
                            status, verification_status, verification_evidence, duration_ms,
                            error_type, error_message, engine, target_method, routing_reason, retries
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.run_id,
                            idx,
                            s.step_id,
                            s.timestamp.isoformat(),
                            s.action,
                            sanitize_text(s.target) if s.target else None,
                            sanitize_text(s.page_url) if s.page_url else None,
                            s.status.value,
                            s.verification_status.value,
                            sanitize_text(s.verification_evidence) if s.verification_evidence else None,
                            s.duration_ms,
                            s.error_type,
                            sanitize_text(s.error_message) if s.error_message else None,
                            engine,
                            s_extra.get("target_method"),
                            sanitize_text(str(s_extra["routing_reason"])) if s_extra.get("routing_reason") else None,
                            int(s_extra.get("retries", 0)),
                        ),
                    )

                for shot in record.screenshots:
                    conn.execute(
                        """
                        INSERT INTO evidence (
                            screenshot_id, run_id, step_id, event_id, label,
                            file_path, full_page, byte_size, captured_at, page_url
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            shot.screenshot_id,
                            record.run_id,
                            shot.step_id,
                            shot.event_id,
                            sanitize_text(shot.label),
                            shot.file_path,
                            1 if shot.full_page else 0,
                            int(shot.byte_size),
                            shot.captured_at.isoformat(),
                            sanitize_text(shot.page_url) if shot.page_url else None,
                        ),
                    )

                for appr in extra.get("approvals", []):
                    if isinstance(appr, dict):
                        conn.execute(
                            """
                            INSERT INTO approvals (run_id, step_id, action, target, reason, approved, decided_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                record.run_id,
                                appr.get("step_id"),
                                str(appr.get("action") or "unknown"),
                                sanitize_text(str(appr["target"])) if appr.get("target") else None,
                                sanitize_text(str(appr["reason"])) if appr.get("reason") else None,
                                1 if appr.get("approved") else 0,
                                str(appr.get("decided_at") or _utc_now_iso()),
                            ),
                        )

                for evt in record.events:
                    conn.execute(
                        """
                        INSERT INTO events (event_id, run_id, timestamp, event_type, step_id, message, payload_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            evt.event_id,
                            record.run_id,
                            evt.timestamp.isoformat(),
                            evt.event_type.value,
                            evt.step_id,
                            sanitize_text(evt.message) if evt.message else None,
                            json.dumps(sanitize_dict(evt.payload or {}), ensure_ascii=False),
                        ),
                    )

                conn.commit()
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to persist run '{record.run_id}': {exc}") from exc

    def list_runs(
        self,
        *,
        status: Optional[str] = None,
        execution_mode: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        query = "SELECT * FROM runs WHERE 1=1"
        params: List[Any] = []
        if status:
            query += " AND LOWER(status) = LOWER(?)"
            params.append(status)
        if execution_mode:
            query += " AND LOWER(execution_mode) = LOWER(?)"
            params.append(execution_mode)
        query += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, int(limit)))

        try:
            with self._connect() as conn:
                rows = conn.execute(query, params).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to list runs: {exc}") from exc

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        try:
            with self._connect() as conn:
                run_row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
                if not run_row:
                    return None
                steps = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM steps WHERE run_id = ? ORDER BY step_index ASC", (run_id,)
                    ).fetchall()
                ]
                evidence = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM evidence WHERE run_id = ? ORDER BY id ASC", (run_id,)).fetchall()
                ]
                approvals = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM approvals WHERE run_id = ? ORDER BY id ASC", (run_id,)).fetchall()
                ]
                events = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY id ASC", (run_id,)).fetchall()
                ]
                return {
                    "run": dict(run_row),
                    "steps": steps,
                    "evidence": evidence,
                    "approvals": approvals,
                    "events": events,
                }
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to load run '{run_id}': {exc}") from exc

    def compare_runs(self, run_id_1: str, run_id_2: str) -> Dict[str, Any]:
        """Compare two persisted runs (metrics, duration, failure categories, and engines)."""
        d1 = self.get_run(run_id_1)
        d2 = self.get_run(run_id_2)
        if not d1:
            raise HistoryDatabaseError(f"Run '{run_id_1}' not found in history database.")
        if not d2:
            raise HistoryDatabaseError(f"Run '{run_id_2}' not found in history database.")

        r1, r2 = d1["run"], d2["run"]
        dur1 = r1.get("duration_ms") or 0.0
        dur2 = r2.get("duration_ms") or 0.0

        def _engines(steps: List[Dict[str, Any]]) -> Dict[str, int]:
            counts: Dict[str, int] = {}
            for s in steps:
                eng = str(s.get("engine") or "none")
                counts[eng] = counts.get(eng, 0) + 1
            return counts

        def _failures(steps: List[Dict[str, Any]]) -> Dict[str, int]:
            counts: Dict[str, int] = {}
            for s in steps:
                if s.get("error_type"):
                    et = str(s["error_type"])
                    counts[et] = counts.get(et, 0) + 1
            return counts

        return {
            "run_1": {
                "run_id": run_id_1,
                "status": r1["status"],
                "execution_mode": r1["execution_mode"],
                "duration_ms": dur1,
                "total_steps": r1["total_steps"],
                "verified_steps": r1["verified_steps"],
                "failed_verifications": r1["failed_verifications"],
                "uncertain_steps": r1["uncertain_steps"],
                "engines": _engines(d1["steps"]),
                "failure_categories": _failures(d1["steps"]),
            },
            "run_2": {
                "run_id": run_id_2,
                "status": r2["status"],
                "execution_mode": r2["execution_mode"],
                "duration_ms": dur2,
                "total_steps": r2["total_steps"],
                "verified_steps": r2["verified_steps"],
                "failed_verifications": r2["failed_verifications"],
                "uncertain_steps": r2["uncertain_steps"],
                "engines": _engines(d2["steps"]),
                "failure_categories": _failures(d2["steps"]),
            },
            "deltas": {
                "status_changed": r1["status"] != r2["status"],
                "duration_ms_delta": round(float(dur2) - float(dur1), 2),
                "total_steps_delta": int(r2["total_steps"]) - int(r1["total_steps"]),
                "verified_steps_delta": int(r2["verified_steps"]) - int(r1["verified_steps"]),
                "failed_verifications_delta": int(r2["failed_verifications"]) - int(r1["failed_verifications"]),
                "uncertain_steps_delta": int(r2["uncertain_steps"]) - int(r1["uncertain_steps"]),
            },
        }

    def backup_database(self, dest_path: Path | str) -> Path:
        """Create a consistent online SQLite backup at dest_path."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as src_conn:
                with sqlite3.connect(str(target), timeout=10.0) as dst_conn:
                    src_conn.backup(dst_conn)
            return target
        except sqlite3.Error as exc:
            raise HistoryDatabaseError(f"Failed to backup history database to '{target}': {exc}") from exc

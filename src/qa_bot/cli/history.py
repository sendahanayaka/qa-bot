"""CLI command group for persistent SQLite run history, comparison, analytics, and backups."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import click

from qa_bot.history.analytics import compute_analytics
from qa_bot.history.db import HistoryDatabaseError, HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.utils.formatting import format_table


def _fmt_dur(ms: Optional[float]) -> str:
    if ms is None:
        return "-"
    if ms < 1000:
        return f"{ms:.0f}ms"
    return f"{ms / 1000.0:.2f}s"


@click.group(name="history", help="Inspect persistent SQLite run history, compare runs, and view analytics.")
def history_group() -> None:
    """Persistent run history command group."""


@history_group.command(name="list")
@click.option("--status", help="Filter by run status (completed, failed, interrupted, timed_out).")
@click.option("--mode", "execution_mode", help="Filter by execution mode (standard, autonomous_scan, workflow_replay).")
@click.option("--limit", type=int, default=20, show_default=True, help="Maximum runs to display.")
@click.pass_context
def list_history_cmd(
    ctx: click.Context,
    status: Optional[str],
    execution_mode: Optional[str],
    limit: int,
) -> None:
    """List persisted execution runs from SQLite history."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        store = HistoryStore(paths.history_db_path)
        runs = store.list_runs(status=status, execution_mode=execution_mode, limit=limit)
    except HistoryDatabaseError as exc:
        raise click.ClickException(str(exc)) from exc

    if not runs:
        click.echo("No historical runs found.")
        return

    headers = ["Run ID", "Status", "Mode", "Duration", "Steps", "Ver/Fail/Unc", "Started At"]
    rows = []
    for r in runs:
        vfu = f"{r['verified_steps']}/{r['failed_verifications']}/{r['uncertain_steps']}"
        rows.append([
            r["run_id"],
            str(r["status"]).upper(),
            r.get("execution_mode") or "standard",
            _fmt_dur(r.get("duration_ms")),
            r["total_steps"],
            vfu,
            str(r["started_at"])[:19],
        ])
    click.echo(format_table(headers, rows))


@history_group.command(name="show")
@click.argument("run_id")
@click.pass_context
def show_history_cmd(ctx: click.Context, run_id: str) -> None:
    """Inspect a persisted run, its steps, approvals, and evidence references."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        store = HistoryStore(paths.history_db_path)
        detail = store.get_run(run_id)
    except HistoryDatabaseError as exc:
        raise click.ClickException(str(exc)) from exc

    if not detail:
        raise click.ClickException(f"Run '{run_id}' not found in SQLite history.")

    r = detail["run"]
    click.echo(f"Run ID:      {r['run_id']}")
    click.echo(f"Status:      {str(r['status']).upper()} | Mode: {r.get('execution_mode', 'standard')}")
    if r.get("workflow_id"):
        click.echo(f"Workflow:    {r['workflow_id']}")
    click.echo(f"Started At:  {r['started_at']}")
    click.echo(f"Duration:    {_fmt_dur(r.get('duration_ms'))} | Retries: {r.get('retries_count', 0)}")
    click.echo(f"Initial URL: {r.get('initial_url') or '-'}")
    click.echo(f"Final URL:   {r.get('final_url') or '-'}")
    click.echo(
        f"Metrics:     {r['total_steps']} steps | {r['verified_steps']} verified | "
        f"{r['failed_verifications']} failed | {r['uncertain_steps']} uncertain"
    )
    if r.get("error_summary"):
        click.echo(f"Error:       {r['error_summary']}")

    steps = detail["steps"]
    if steps:
        click.echo(f"\nSteps ({len(steps)}):")
        headers = ["#", "Engine", "Action", "Target", "Verification", "Duration", "Error"]
        rows = [
            [
                s["step_index"],
                s.get("engine") or "-",
                s["action"],
                str(s.get("target") or "-")[:28],
                str(s["verification_status"]).upper(),
                _fmt_dur(s.get("duration_ms")),
                str(s.get("error_message") or "-")[:36],
            ]
            for s in steps
        ]
        click.echo(format_table(headers, rows))

    if detail["evidence"]:
        click.echo(f"\nEvidence ({len(detail['evidence'])}):")
        for ev in detail["evidence"]:
            click.echo(f"  - [{ev['label']}] {ev['file_path']} ({ev['byte_size']} bytes)")


@history_group.command(name="compare")
@click.argument("run_id_1")
@click.argument("run_id_2")
@click.pass_context
def compare_history_cmd(ctx: click.Context, run_id_1: str, run_id_2: str) -> None:
    """Compare two persisted runs (status, duration, steps, verifications, engines)."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        store = HistoryStore(paths.history_db_path)
        cmp_data = store.compare_runs(run_id_1, run_id_2)
    except HistoryDatabaseError as exc:
        raise click.ClickException(str(exc)) from exc

    r1, r2, d = cmp_data["run_1"], cmp_data["run_2"], cmp_data["deltas"]
    headers = ["Metric", run_id_1, run_id_2, "Delta"]
    rows = [
        ["Status", r1["status"].upper(), r2["status"].upper(), "CHANGED" if d["status_changed"] else "SAME"],
        ["Mode", r1["execution_mode"], r2["execution_mode"], "-"],
        ["Duration", _fmt_dur(r1["duration_ms"]), _fmt_dur(r2["duration_ms"]), f"{d['duration_ms_delta']:+.0f}ms"],
        ["Total Steps", r1["total_steps"], r2["total_steps"], f"{d['total_steps_delta']:+d}"],
        ["Verified", r1["verified_steps"], r2["verified_steps"], f"{d['verified_steps_delta']:+d}"],
        ["Failed Verif.", r1["failed_verifications"], r2["failed_verifications"], f"{d['failed_verifications_delta']:+d}"],
        ["Uncertain", r1["uncertain_steps"], r2["uncertain_steps"], f"{d['uncertain_steps_delta']:+d}"],
        ["Engines", str(r1["engines"]), str(r2["engines"]), "-"],
    ]
    click.echo(format_table(headers, rows))


@history_group.command(name="analytics")
@click.option("--status", help="Filter runs by status.")
@click.option("--mode", "execution_mode", help="Filter runs by execution mode.")
@click.option("--engine", help="Filter by engine (cdp_browser, windows_desktop, vision_fallback).")
@click.pass_context
def analytics_cmd(
    ctx: click.Context,
    status: Optional[str],
    execution_mode: Optional[str],
    engine: Optional[str],
) -> None:
    """Display historical execution analytics calculated from persisted SQLite data."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        store = HistoryStore(paths.history_db_path)
        stats = compute_analytics(store, status=status, execution_mode=execution_mode, engine=engine)
    except HistoryDatabaseError as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(
        f"Runs:          {stats['total_runs']} total | {stats['completed_runs']} completed | "
        f"{stats['failed_runs']} failed | {stats['interrupted_runs']} interrupted | "
        f"{stats['uncertain_runs']} with uncertain steps"
    )
    click.echo(
        f"Rates:         Success {stats['success_rate_pct']:.1f}% | Failure {stats['failure_rate_pct']:.1f}%"
    )
    click.echo(
        f"Durations:     Total {_fmt_dur(stats['total_duration_ms'])} | Avg {_fmt_dur(stats['avg_duration_ms'])} | "
        f"Retries: {stats['total_retries']}"
    )
    v = stats["verifications"]
    click.echo(
        f"Verification:  {stats['total_steps']} steps | {v['verified']} verified ({stats['verification_coverage_pct']:.1f}%) | "
        f"{v['failed']} failed | {v['uncertain']} uncertain"
    )
    click.echo(f"Engines:       {stats['engine_usage'] or '{}'}")
    click.echo(f"Failures:      {stats['failure_categories'] or '{}'}")
    wr = stats["workflow_replay"]
    click.echo(
        f"Replay:        {wr['total_runs']} runs | {wr['completed_runs']} completed ({wr['success_rate_pct']:.1f}%)"
    )


@history_group.command(name="backup")
@click.option("--output", "-o", type=click.Path(exists=False), help="Optional destination backup file path.")
@click.pass_context
def backup_history_cmd(ctx: click.Context, output: Optional[str]) -> None:
    """Create a consistent SQLite backup of the execution history database."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    dest = Path(output) if output else (
        paths.backups_dir / f"qa_bot_history_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.sqlite3"
    )
    try:
        store = HistoryStore(paths.history_db_path)
        written = store.backup_database(dest)
    except HistoryDatabaseError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"History backup created: {written}")

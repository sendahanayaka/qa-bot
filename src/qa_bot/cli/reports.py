"""CLI command group for viewing, locating, and opening execution reports."""

from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict
import webbrowser

import click

from qa_bot.paths.manager import AppPaths
from qa_bot.utils.formatting import format_table


def _resolve_safe_run_dir(paths: AppPaths, run_id: str) -> Path:
    """Validate run_id against path traversal and ensure it exists inside runs_dir."""
    try:
        run_dir = paths.resolve_run_dir_safe(run_id)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    if not run_dir.is_dir():
        raise click.ClickException(f"Run '{run_id}' not found in {paths.runs_dir}.")
    return run_dir


def _load_run_data(paths: AppPaths, run_id: str) -> Dict[str, Any]:
    """Load run.json (or reports/report.json / legacy run_result.json) for a validated run_id."""
    run_dir = _resolve_safe_run_dir(paths, run_id)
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
            except Exception as exc:
                raise click.ClickException(f"Error parsing '{candidate.name}' for run '{run_id}': {exc}") from exc

    raise click.ClickException(f"No run record or report JSON found in: {run_dir}")


def _format_duration_ms(duration_ms: Any) -> str:
    if duration_ms is None:
        return "-"
    try:
        val = float(duration_ms)
    except (TypeError, ValueError):
        return "-"
    if val < 1000:
        return f"{val:.0f} ms"
    return f"{val / 1000.0:.2f} s"


@click.group(name="reports")
def reports_group() -> None:
    """Inspect, locate, and open execution reports and run artifacts."""
    pass


@reports_group.command(name="list")
@click.option("--limit", "-n", type=int, default=15, show_default=True, help="Maximum runs to display.")
@click.pass_context
def list_reports(ctx: click.Context, limit: int) -> None:
    """List available execution runs with run ID, date, status, and duration."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    runs_dir = paths.runs_dir

    if not runs_dir.exists():
        click.echo(f"No runs directory found at: {runs_dir}")
        return

    run_folders = [p for p in runs_dir.iterdir() if p.is_dir()]
    run_folders.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    if not run_folders:
        click.echo(f"No execution runs found in: {runs_dir}")
        return

    headers = ["Run ID", "Date", "Status", "Duration", "Steps"]
    rows = []
    for folder in run_folders[:limit]:
        run_id = folder.name
        date_str = datetime.fromtimestamp(folder.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        status = "unknown"
        duration = "-"
        steps_count = "-"

        for candidate in (folder / "run.json", folder / "reports" / "report.json", folder / "run_result.json"):
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text(encoding="utf-8"))
                    status = str(data.get("status", "unknown"))
                    if data.get("started_at"):
                        date_str = str(data["started_at"])[:19].replace("T", " ")
                    duration = _format_duration_ms(data.get("duration_ms"))
                    steps = data.get("steps")
                    if isinstance(steps, list):
                        steps_count = str(len(steps))
                    elif "total_steps" in data:
                        steps_count = str(data["total_steps"])
                except Exception:
                    status = "error reading"
                break

        rows.append([run_id, date_str, status, duration, steps_count])

    click.echo(format_table(headers, rows))


@reports_group.command(name="show")
@click.argument("run_id")
@click.pass_context
def show_report(ctx: click.Context, run_id: str) -> None:
    """Display a readable run summary and step outcomes."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    data = _load_run_data(paths, run_id)

    click.echo(f"Run ID:      {data.get('run_id', run_id)}")
    click.echo(f"Status:      {str(data.get('status', 'unknown')).upper()}")
    click.echo(f"Started At:  {data.get('started_at', '-')}")
    click.echo(f"Ended At:    {data.get('ended_at', data.get('finished_at', '-'))}")
    click.echo(f"Duration:    {_format_duration_ms(data.get('duration_ms'))}")
    click.echo(f"Initial URL: {data.get('initial_url', '-')}")
    click.echo(f"Final URL:   {data.get('final_url', '-')}")

    if data.get("error_summary"):
        click.echo(f"Error:       {data['error_summary']}")

    metrics = data.get("summary_metrics") or {}
    ver_counts = metrics.get("verifications", {})
    if metrics:
        click.echo(
            f"Steps:       {metrics.get('total_steps', 0)} executed | "
            f"{ver_counts.get('verified', 0)} verified | "
            f"{ver_counts.get('failed', 0)} failed | "
            f"{ver_counts.get('uncertain', 0)} uncertain"
        )

    scan_data = data.get("scan_data")
    if isinstance(scan_data, dict):
        reached = scan_data.get("reached", {})
        limits = scan_data.get("limits", {})
        test_results = scan_data.get("test_results", [])
        gen_tests = scan_data.get("generated_tests", [])
        tests_executed = reached.get(
            "tests_executed",
            sum(
                1 for tr in test_results
                if str(tr.get("status", "")) in ("executed", "verified", "failed", "uncertain")
            ),
        )
        tests_verified = reached.get("tests_verified", sum(1 for tr in test_results if str(tr.get("status", "")) == "verified"))
        tests_failed = reached.get("tests_failed", sum(1 for tr in test_results if str(tr.get("status", "")) == "failed"))
        tests_uncertain = reached.get("tests_uncertain", sum(1 for tr in test_results if str(tr.get("status", "")) == "uncertain"))
        tests_approval = reached.get("tests_requires_approval", sum(1 for tr in test_results if str(tr.get("status", "")) == "requires_approval"))
        click.echo(
            f"Scan:        {reached.get('pages_visited', 0)}/{limits.get('max_pages', '?')} pages visited | "
            f"Stop Reason: {scan_data.get('stop_reason', '-')}"
        )
        click.echo(
            f"Tests:       {len(gen_tests)} proposed | {tests_executed} executed "
            f"({tests_verified} verified, {tests_failed} failed, {tests_uncertain} uncertain) | "
            f"{tests_approval} requiring approval"
        )

    steps = data.get("steps", [])
    if isinstance(steps, list) and steps:
        click.echo(f"\nSteps ({len(steps)}):")
        headers = ["#", "Action", "Target", "Verification", "Duration", "Evidence / Error"]
        rows = []
        for idx, s in enumerate(steps, start=1):
            action = s.get("action") or s.get("action_type") or "-"
            target = str(s.get("target") or "-")[:32]
            ver = str(s.get("verification_status", "-")).upper()
            dur = _format_duration_ms(s.get("duration_ms"))
            note = s.get("error_message") or s.get("verification_evidence") or s.get("verification_notes") or "-"
            rows.append([idx, action, target, ver, dur, str(note)[:48]])
        click.echo(format_table(headers, rows))
    else:
        click.echo("\nSteps:       0 recorded")

    shots = data.get("screenshots", [])
    if isinstance(shots, list):
        click.echo(f"\nScreenshots: {len(shots)}")


@reports_group.command(name="path")
@click.argument("run_id")
@click.pass_context
def report_paths(ctx: click.Context, run_id: str) -> None:
    """Print local artifact and report file paths for a run."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    run_dir = _resolve_safe_run_dir(paths, run_id)

    html_path = paths.get_run_report_html_path(run_id)
    json_path = paths.get_run_report_json_path(run_id)
    run_json = paths.get_run_json_path(run_id)
    events_path = paths.get_run_events_path(run_id)
    shots_dir = paths.get_run_screenshots_dir(run_id)

    rows = [
        ["Run Directory", str(run_dir), "Yes" if run_dir.is_dir() else "No"],
        ["Run Record (run.json)", str(run_json), "Yes" if run_json.is_file() else "No"],
        ["Events Log (events.jsonl)", str(events_path), "Yes" if events_path.is_file() else "No"],
        ["HTML Report", str(html_path), "Yes" if html_path.is_file() else "No"],
        ["JSON Report", str(json_path), "Yes" if json_path.is_file() else "No"],
        ["Screenshots Directory", str(shots_dir), "Yes" if shots_dir.is_dir() else "No"],
    ]
    click.echo(format_table(["Artifact", "Path", "Exists"], rows))


@reports_group.command(name="open")
@click.argument("run_id")
@click.pass_context
def open_report(ctx: click.Context, run_id: str) -> None:
    """Open the generated HTML execution report in the default browser."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    _resolve_safe_run_dir(paths, run_id)
    html_path = paths.get_run_report_html_path(run_id)

    if not html_path.is_file():
        raise click.ClickException(
            f"HTML report not found for run '{run_id}' at: {html_path}. "
            "Ensure the run was finalized (e.g. via 'qa-bot browser close' or '--close')."
        )

    click.echo(f"Opening HTML report: {html_path}")
    if sys.platform == "win32":
        os.startfile(str(html_path))  # type: ignore[attr-defined]
    else:
        webbrowser.open(html_path.as_uri())

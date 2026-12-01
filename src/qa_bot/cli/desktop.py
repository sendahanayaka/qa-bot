"""Desktop automation CLI commands (Windows UI Automation, inspection, screenshots, and guided tasks)."""

import sys
from typing import Optional
import click

from qa_bot.ai.exceptions import AIConfigurationError
from qa_bot.ai.provider import OpenRouterProvider
from qa_bot.config.settings import QABotConfig, SafetyConfig
from qa_bot.core.status import RunStatus
from qa_bot.desktop.agent import DesktopProposedAction, DesktopTaskAgent
from qa_bot.desktop.engine import WindowsDesktopEngine
from qa_bot.desktop.exceptions import DesktopError
from qa_bot.desktop.ocr import TesseractOCRProvider
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter
from qa_bot.utils.formatting import format_table


def _interactive_desktop_approval(action: DesktopProposedAction, target_desc: str) -> bool:
    click.echo(f"\n[APPROVAL REQUIRED] Consequential desktop action: {action.action.value} -> {target_desc}")
    click.echo(f"  Reason: {action.reasoning}")
    return click.confirm("Approve and execute this desktop action?", default=False)


@click.group(
    name="desktop",
    help="Windows desktop UI Automation, inspection, screenshots, and guided tasks.",
)
def desktop_group() -> None:
    """Windows desktop automation command group."""


@desktop_group.command(name="windows")
@click.option("--all", "include_hidden", is_flag=True, help="Include hidden or untitled windows.")
@click.pass_context
def list_windows_cmd(ctx: click.Context, include_hidden: bool) -> None:
    """List visible Windows application windows and metadata."""
    app_cfg: QABotConfig = ctx.obj.get("config", QABotConfig())
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    engine = WindowsDesktopEngine(paths=paths, config=app_cfg.desktop)

    try:
        windows = engine.list_windows(visible_only=not include_hidden)
    except DesktopError as exc:
        raise click.ClickException(str(exc)) from exc

    if not windows:
        click.echo("No matching desktop windows found.")
        return

    headers = ["Handle", "PID", "Process", "Visible", "Title", "Bounds"]
    rows = []
    for w in windows:
        b = f"{w.bounding_box.x},{w.bounding_box.y} {w.bounding_box.width}x{w.bounding_box.height}" if w.bounding_box else "-"
        rows.append([
            w.handle,
            w.process_id or "-",
            w.process_name or "-",
            "Yes" if w.visible else "No",
            w.title[:48],
            b,
        ])
    click.echo(format_table(headers, rows))


@desktop_group.command(name="inspect")
@click.option("--window-title", help="Target window title (exact or substring).")
@click.option("--handle", type=int, help="Target window handle (HWND).")
@click.option("--max-depth", type=int, default=3, show_default=True, help="Maximum UIA tree depth.")
@click.option("--max-controls", type=int, default=80, show_default=True, help="Maximum controls to list.")
@click.pass_context
def inspect_window_cmd(
    ctx: click.Context,
    window_title: Optional[str],
    handle: Optional[int],
    max_depth: int,
    max_controls: int,
) -> None:
    """Read-only inspection of a Windows application window and its control hierarchy."""
    if not window_title and handle is None:
        raise click.ClickException("Provide --window-title or --handle to inspect a window.")

    app_cfg: QABotConfig = ctx.obj.get("config", QABotConfig())
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    engine = WindowsDesktopEngine(paths=paths, config=app_cfg.desktop)

    try:
        snap = engine.inspect_window(
            title=window_title,
            handle=handle,
            max_depth=max_depth,
            max_controls=max_controls,
        )
    except DesktopError as exc:
        raise click.ClickException(str(exc)) from exc

    w = snap.window
    click.echo(f"Window:  {w.title} (HWND={w.handle}, PID={w.process_id}, Process={w.process_name or '-'})")
    if w.bounding_box:
        click.echo(f"Bounds:  x={w.bounding_box.x}, y={w.bounding_box.y}, {w.bounding_box.width}x{w.bounding_box.height}")
    click.echo(f"Controls ({len(snap.controls)}):")
    if not snap.controls:
        click.echo("  (no child controls exposed)")
        return

    headers = ["Depth", "Type", "Name", "AutomationId", "Vis/En", "Bounds"]
    rows = []
    for c in snap.controls:
        b = f"{c.bounding_box.x},{c.bounding_box.y} {c.bounding_box.width}x{c.bounding_box.height}" if c.bounding_box else "-"
        rows.append([
            c.depth,
            c.control_type,
            (c.name or "-")[:34],
            (c.automation_id or "-")[:24],
            f"{'Y' if c.visible else 'N'}/{'Y' if c.enabled else 'N'}",
            b,
        ])
    click.echo(format_table(headers, rows))


@desktop_group.command(name="screenshot")
@click.option("--window-title", help="Optional target window title.")
@click.option("--handle", type=int, help="Optional target window handle (HWND).")
@click.option("--window-only", is_flag=True, help="Capture only the selected window bounds instead of full screen.")
@click.option("--label", default="desktop", show_default=True, help="Screenshot label.")
@click.pass_context
def screenshot_cmd(
    ctx: click.Context,
    window_title: Optional[str],
    handle: Optional[int],
    window_only: bool,
    label: str,
) -> None:
    """Capture a desktop or window screenshot and generate a run report."""
    app_cfg: QABotConfig = ctx.obj.get("config", QABotConfig())
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    engine = WindowsDesktopEngine(paths=paths, config=app_cfg.desktop, run_id=reporter.run_id, reporter=reporter)

    reporter.start_run(initial_url=window_title or "desktop")
    try:
        resolved_handle = handle
        if window_only and window_title and resolved_handle is None:
            resolved_handle = engine.select_window(title=window_title).handle
        res = engine.capture_screenshot(
            label=label,
            window_handle=resolved_handle,
            full_screen=not window_only,
        )
        status = RunStatus.COMPLETED if res.executed else RunStatus.FAILED
        report_paths = reporter.finalize(status=status, error_summary=res.error_message)
        if not res.executed:
            raise click.ClickException(res.error_message or "Desktop screenshot failed.")
        click.echo(f"Screenshot: {res.data.get('file_path')}")
        for fmt, rpath in report_paths.items():
            click.echo(f"Report ({fmt.upper()}): {rpath}")
    except DesktopError as exc:
        reporter.finalize(status=RunStatus.FAILED, error_summary=str(exc))
        raise click.ClickException(str(exc)) from exc


@desktop_group.command(name="test")
@click.option("--goal", required=True, help="Explicit natural-language desktop testing goal.")
@click.option("--window-title", help="Target window title (exact or substring).")
@click.option("--handle", type=int, help="Target window handle (HWND).")
@click.option("--max-steps", type=int, help="Override maximum agent steps.")
@click.option("--timeout", "timeout_seconds", type=float, help="Override execution timeout in seconds.")
@click.option("--yes", is_flag=True, help="Auto-approve consequential desktop actions.")
@click.pass_context
def desktop_test_cmd(
    ctx: click.Context,
    goal: str,
    window_title: Optional[str],
    handle: Optional[int],
    max_steps: Optional[int],
    timeout_seconds: Optional[float],
    yes: bool,
) -> None:
    """Execute an explicitly requested bounded desktop testing task."""
    if not window_title and handle is None:
        raise click.ClickException("Provide --window-title or --handle to scope the desktop task safely.")

    app_cfg: QABotConfig = ctx.obj.get("config", QABotConfig())
    paths: AppPaths = ctx.obj.get("paths", AppPaths())

    try:
        provider = OpenRouterProvider(
            api_key=app_cfg.ai.openrouter_api_key,
            model=app_cfg.ai.openrouter_model,
            base_url=app_cfg.ai.openrouter_base_url,
            timeout_seconds=float(app_cfg.ai.openrouter_timeout_seconds),
        )
    except AIConfigurationError as exc:
        raise click.ClickException(str(exc)) from exc

    safety_cfg: SafetyConfig = app_cfg.safety.model_copy()
    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    engine = WindowsDesktopEngine(paths=paths, config=app_cfg.desktop, run_id=reporter.run_id, reporter=reporter)
    ocr = TesseractOCRProvider(tesseract_cmd=app_cfg.desktop.tesseract_cmd)
    router = HybridEngineRouter(
        desktop_engine=engine,
        ocr_provider=ocr,
        desktop_config=app_cfg.desktop,
        reporter=reporter,
    )
    approval_cb = (lambda _a, _t: True) if yes else _interactive_desktop_approval

    agent = DesktopTaskAgent(
        desktop_engine=engine,
        router=router,
        provider=provider,
        safety=safety_cfg,
        reporter=reporter,
        approval_callback=approval_cb,
    )

    try:
        result = agent.run(
            goal=goal,
            window_title=window_title,
            window_handle=handle,
            max_steps=max_steps,
            timeout_seconds=timeout_seconds,
        )
    except DesktopError as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"\nDesktop Task Status: {result.status.value.upper()} | Steps: {result.steps_executed}")
    click.echo(f"Summary: {result.summary}")
    for fmt, rpath in result.report_paths.items():
        click.echo(f"Report ({fmt.upper()}): {rpath}")

    if result.status != RunStatus.COMPLETED:
        sys.exit(1)

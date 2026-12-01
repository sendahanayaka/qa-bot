"""CLI command group for direct CDP browser control and inspection."""

import sys
from typing import Any, Optional
import click

from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import BrowserError
from qa_bot.browser.models import ActionResult
from qa_bot.config.settings import BrowserConfig, QABotConfig
from qa_bot.core.status import RunStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.utils.formatting import format_table


def _build_browser_config(
    ctx: click.Context,
    browser_channel: Optional[str] = None,
    executable_path: Optional[str] = None,
    headless: Optional[bool] = None,
) -> BrowserConfig:
    """Merge QABotConfig.browser with CLI flags."""
    app_cfg: QABotConfig = ctx.obj["config"]
    cfg = app_cfg.browser.model_copy()
    if browser_channel:
        cfg.channel = browser_channel
    if executable_path:
        cfg.executable_path = executable_path
    if headless is not None:
        cfg.headless = headless
    return cfg


def _acquire_engine(
    ctx: click.Context,
    url: Optional[str] = None,
    browser_channel: Optional[str] = None,
    executable_path: Optional[str] = None,
    headless: Optional[bool] = None,
) -> tuple[BrowserEngine, bool]:
    """Attach to an active QA Bot browser session or launch a new one with RunReporter.

    Returns:
        Tuple of (BrowserEngine, launched_new: bool)
    """
    paths: AppPaths = ctx.obj["paths"]
    app_cfg: QABotConfig = ctx.obj["config"]
    cfg = _build_browser_config(ctx, browser_channel, executable_path, headless)
    engine = BrowserEngine(paths=paths, config=cfg)

    if engine.attach_to_active():
        engine.reporter = RunReporter.resume(
            engine.run_id,
            paths=paths,
            emit_terminal=True,
            reports_config=app_cfg.reports,
        )
        if url:
            nav_res = engine.navigate(url)
            if nav_res.verification_status == VerificationStatus.FAILED:
                raise click.ClickException(nav_res.error_message or nav_res.verification_notes)
        return engine, False

    if not url:
        raise click.ClickException(
            "No active QA Bot browser session found. "
            "Start one with 'qa-bot browser open --url <URL>' or pass '--url <URL>'."
        )

    # Launch a new browser instance with a fresh RunReporter
    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)
    engine.start(initial_url=url or "about:blank")
    return engine, True


def _print_report_paths(engine: BrowserEngine) -> None:
    """Display generated report paths if finalized."""
    if engine.reporter and engine.reporter.record.report_paths:
        for fmt, rpath in engine.reporter.record.report_paths.items():
            click.echo(f"  Report ({fmt.upper()}): {rpath}")


def _report_action_result(result: ActionResult, has_reporter: bool = True) -> None:
    """Exit non-zero on failure; print fallback summary only if no RunReporter emitted progress."""
    if not has_reporter:
        status_label = result.verification_status.value.upper()
        click.echo(f"[{status_label}] {result.action}: {result.verification_notes}")
        if result.before_url and result.after_url and result.before_url != result.after_url:
            click.echo(f"  URL: {result.before_url} -> {result.after_url}")
        for ev in result.evidence:
            click.echo(f"  Evidence ({ev.evidence_type}): {ev.file_path}")
    if result.verification_status == VerificationStatus.FAILED:
        if not has_reporter and result.error_message:
            click.echo(f"  Error: {result.error_message}", err=True)
        sys.exit(1)


def _execute_with_lifecycle(
    ctx: click.Context,
    url: Optional[str],
    keep_open: Optional[bool],
    action_fn: Any,
) -> None:
    """Acquire browser engine, run action_fn(engine), handle errors/interrupts, and finalize if closing."""
    engine, launched_new = _acquire_engine(ctx, url=url)
    effective_keep = (not launched_new) if keep_open is None else keep_open
    run_status: Optional[RunStatus] = None
    error_summary: Optional[str] = None
    try:
        res: ActionResult = action_fn(engine)
        if res.verification_status == VerificationStatus.FAILED:
            run_status = RunStatus.FAILED
            error_summary = res.error_message or res.verification_notes
        _report_action_result(res, has_reporter=engine.reporter is not None)
    except KeyboardInterrupt:
        effective_keep = False
        run_status = RunStatus.INTERRUPTED
        error_summary = "Interrupted by user."
        sys.exit(130)
    except BrowserError as exc:
        run_status = RunStatus.FAILED
        error_summary = str(exc)
        raise click.ClickException(str(exc)) from exc
    finally:
        engine.close(keep_open=effective_keep, run_status=run_status, error_summary=error_summary)
        if not effective_keep:
            _print_report_paths(engine)


@click.group(name="browser")
def browser_group() -> None:
    """Direct CDP browser automation and DOM inspection (Chrome / Edge)."""
    pass


@browser_group.command(name="open")
@click.option("--url", "-u", required=True, type=str, help="URL to open in the browser.")
@click.option("--browser", "-b", "browser_channel", type=click.Choice(["chrome", "edge", "auto"], case_sensitive=False), help="Browser channel to launch.")
@click.option("--executable-path", type=click.Path(exists=True), help="Explicit path to Chrome or Edge executable.")
@click.option("--headless", is_flag=True, default=None, help="Run in headless mode (default is visible/headed).")
@click.option("--keep-open/--close", "keep_open", default=True, show_default=True, help="Keep browser open after opening URL.")
@click.pass_context
def open_url(
    ctx: click.Context,
    url: str,
    browser_channel: Optional[str],
    executable_path: Optional[str],
    headless: Optional[bool],
    keep_open: bool,
) -> None:
    """Launch Chrome/Edge via CDP and navigate to a URL."""
    paths: AppPaths = ctx.obj["paths"]
    app_cfg: QABotConfig = ctx.obj["config"]
    cfg = _build_browser_config(ctx, browser_channel, executable_path, headless)
    engine = BrowserEngine(paths=paths, config=cfg)

    run_status: Optional[RunStatus] = None
    error_summary: Optional[str] = None
    try:
        if engine.attach_to_active():
            engine.reporter = RunReporter.resume(
                engine.run_id,
                paths=paths,
                emit_terminal=True,
                reports_config=app_cfg.reports,
            )
            res = engine.navigate(url)
        else:
            reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
            engine.run_id = reporter.run_id
            engine.reporter = reporter
            engine.start(initial_url="about:blank")
            res = engine.navigate(url)

        if res.verification_status == VerificationStatus.FAILED:
            run_status = RunStatus.FAILED
            error_summary = res.error_message or res.verification_notes
        _report_action_result(res, has_reporter=True)
    except KeyboardInterrupt:
        click.echo("\nInterrupted by user; cleaning up browser...", err=True)
        run_status = RunStatus.INTERRUPTED
        error_summary = "Interrupted by user."
        keep_open = False
        sys.exit(130)
    except BrowserError as exc:
        run_status = RunStatus.FAILED
        error_summary = str(exc)
        keep_open = False
        raise click.ClickException(str(exc)) from exc
    finally:
        if engine.is_connected or not keep_open:
            engine.close(keep_open=keep_open, run_status=run_status, error_summary=error_summary)
            if not keep_open:
                _print_report_paths(engine)


@browser_group.command(name="inspect")
@click.option("--url", "-u", type=str, help="Optional URL to navigate to before inspecting.")
@click.option("--max-elements", "-n", type=int, default=30, show_default=True, help="Maximum interactive elements to display.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after command completes.")
@click.pass_context
def inspect_page(
    ctx: click.Context,
    url: Optional[str],
    max_elements: int,
    keep_open: Optional[bool],
) -> None:
    """Inspect the current page DOM and list visible interactive elements."""
    engine, launched_new = _acquire_engine(ctx, url=url)
    effective_keep = (not launched_new) if keep_open is None else keep_open
    try:
        snapshot = engine.get_dom_snapshot(max_elements=max_elements)
        targets = engine.list_targets()
        click.echo(f"URL:         {snapshot.url}")
        click.echo(f"Title:       {snapshot.title}")
        click.echo(f"ReadyState:  {snapshot.ready_state}")
        click.echo(f"Open Tabs:   {sum(1 for t in targets if t.target_type == 'page')}")
        click.echo(f"Elements:    {len(snapshot.elements)} visible interactive elements shown")

        if snapshot.elements:
            headers = ["Tag", "Role", "Enabled", "Text", "Selector"]
            rows = [
                [
                    el.tag,
                    el.role or "-",
                    "Yes" if el.enabled else "No",
                    (el.text[:32] + "...") if len(el.text) > 35 else el.text,
                    (el.selector or "")[:45],
                ]
                for el in snapshot.elements
            ]
            click.echo("\n" + format_table(headers, rows))
    except KeyboardInterrupt:
        effective_keep = False
        sys.exit(130)
    except BrowserError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        engine.close(keep_open=effective_keep)


@browser_group.command(name="click")
@click.option("--selector", "-s", type=str, help="CSS selector of target element.")
@click.option("--text", "-t", type=str, help="Visible text of target element.")
@click.option("--role", "-r", type=str, help="Accessible role of target element (e.g. button, link).")
@click.option("--url", "-u", type=str, help="Optional URL to open before clicking.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after clicking.")
@click.pass_context
def click_element(
    ctx: click.Context,
    selector: Optional[str],
    text: Optional[str],
    role: Optional[str],
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Click a visible, enabled element and verify the outcome."""
    if not any([selector, text, role]):
        raise click.UsageError("Provide at least one of --selector, --text, or --role.")

    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.click(selector=selector, text=text, role=role),
    )


@browser_group.command(name="type")
@click.option("--text", "-t", "input_text", required=True, type=str, help="Text to type into the target element.")
@click.option("--selector", "-s", type=str, help="CSS selector of target input element.")
@click.option("--target-text", type=str, help="Visible text/placeholder/aria-label of target input.")
@click.option("--role", "-r", type=str, help="Accessible role of target input (e.g. textbox).")
@click.option("--no-clear", is_flag=True, default=False, help="Do not clear existing text before typing.")
@click.option("--url", "-u", type=str, help="Optional URL to open before typing.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after typing.")
@click.pass_context
def type_into_element(
    ctx: click.Context,
    input_text: str,
    selector: Optional[str],
    target_text: Optional[str],
    role: Optional[str],
    no_clear: bool,
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Type text into an editable element and verify the resulting value."""
    if not any([selector, target_text, role]):
        raise click.UsageError("Provide at least one of --selector, --target-text, or --role.")

    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.type_text(
            input_text=input_text,
            selector=selector,
            text=target_text,
            role=role,
            clear_first=not no_clear,
        ),
    )


@browser_group.command(name="key")
@click.argument("key_combo")
@click.option("--url", "-u", type=str, help="Optional URL to open before sending key.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after sending key.")
@click.pass_context
def send_key(
    ctx: click.Context,
    key_combo: str,
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Send keyboard input (e.g. Enter, Tab, Escape, Ctrl+A)."""
    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.press_key(key_combo),
    )


@browser_group.command(name="hover")
@click.option("--selector", "-s", type=str, help="CSS selector of target element.")
@click.option("--text", "-t", type=str, help="Visible text of target element.")
@click.option("--role", "-r", type=str, help="Accessible role of target element.")
@click.option("--url", "-u", type=str, help="Optional URL to open before hovering.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after hovering.")
@click.pass_context
def hover_element(
    ctx: click.Context,
    selector: Optional[str],
    text: Optional[str],
    role: Optional[str],
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Hover the mouse pointer over a visible element."""
    if not any([selector, text, role]):
        raise click.UsageError("Provide at least one of --selector, --text, or --role.")

    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.hover(selector=selector, text=text, role=role),
    )


@browser_group.command(name="scroll")
@click.option(
    "--direction",
    "-d",
    type=click.Choice(["down", "up", "left", "right", "top", "bottom", "into_view"], case_sensitive=False),
    default="down",
    show_default=True,
    help="Scroll direction or 'into_view' for a specific selector.",
)
@click.option("--amount", "-a", type=int, default=400, show_default=True, help="Pixels to scroll.")
@click.option("--selector", "-s", type=str, help="Optional container selector or target element for 'into_view'.")
@click.option("--url", "-u", type=str, help="Optional URL to open before scrolling.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after scrolling.")
@click.pass_context
def scroll_page(
    ctx: click.Context,
    direction: str,
    amount: int,
    selector: Optional[str],
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Scroll the page or a container element."""
    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.scroll(direction=direction, amount=amount, selector=selector),
    )


@browser_group.command(name="screenshot")
@click.option("--label", "-l", type=str, default="manual", show_default=True, help="Label included in screenshot filename.")
@click.option("--full-page", is_flag=True, default=False, help="Capture full scrollable page instead of viewport only.")
@click.option("--url", "-u", type=str, help="Optional URL to open before capturing screenshot.")
@click.option("--keep-open/--close", "keep_open", default=None, help="Keep browser open after capturing screenshot.")
@click.pass_context
def capture_screenshot(
    ctx: click.Context,
    label: str,
    full_page: bool,
    url: Optional[str],
    keep_open: Optional[bool],
) -> None:
    """Capture a viewport or full-page screenshot and save it locally."""
    _execute_with_lifecycle(
        ctx,
        url=url,
        keep_open=keep_open,
        action_fn=lambda eng: eng.capture_screenshot(label=label, full_page=full_page),
    )


@browser_group.command(name="close")
@click.pass_context
def close_browser(ctx: click.Context) -> None:
    """Gracefully close the active QA Bot browser session and finalize its report."""
    paths: AppPaths = ctx.obj["paths"]
    app_cfg: QABotConfig = ctx.obj["config"]
    cfg = _build_browser_config(ctx)
    engine = BrowserEngine(paths=paths, config=cfg)

    if engine.attach_to_active():
        pid = engine.session_info.pid if engine.session_info else "unknown"
        engine.reporter = RunReporter.resume(
            engine.run_id,
            paths=paths,
            emit_terminal=True,
            reports_config=app_cfg.reports,
        )
        engine.close(keep_open=False, run_status=RunStatus.COMPLETED)
        click.echo(f"Closed QA Bot browser session (PID {pid}).")
        _print_report_paths(engine)
    else:
        # Clean up any stale session file if process already exited
        engine.close(keep_open=False)
        click.echo("No active QA Bot browser session found.")

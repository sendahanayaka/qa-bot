"""CLI command group for Autonomous Website Scanning."""

import sys
from typing import Optional, Tuple
import click

from qa_bot.browser.engine import BrowserEngine
from qa_bot.config.settings import QABotConfig
from qa_bot.core.status import RunStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.models import CrawlScope, GeneratedTestCase, ScanTestStatus
from qa_bot.scan.runner import AutonomousScanOrchestrator
from qa_bot.scan.url_utils import normalize_url, validate_crawl_target
from qa_bot.utils.formatting import validate_url


def _interactive_scan_approval(test_case: GeneratedTestCase) -> bool:
    """Prompt the user before executing a consequential scan test."""
    click.echo(f"\n[APPROVAL REQUIRED] Test '{test_case.title}' on {test_case.source_page_url}")
    for idx, step in enumerate(test_case.steps, start=1):
        tgt = step.target.describe() if step.target else (step.url or "")
        click.echo(f"  Step {idx}: {step.action.value} -> {tgt}")
    return click.confirm("Do you approve executing this consequential test?", default=False)


@click.group(name="scan", invoke_without_command=True)
@click.option("--url", "-u", type=str, help="Target website URL for autonomous page discovery and testing.")
@click.option("--max-pages", "-m", type=int, help="Maximum number of pages to crawl.")
@click.option("--max-depth", "--depth", "-d", "max_depth", type=int, help="Maximum link depth from start URL.")
@click.option("--timeout", "-t", type=int, help="Maximum scan execution time in seconds.")
@click.option(
    "--scope",
    type=click.Choice(["same-origin", "allowlist"], case_sensitive=False),
    help="Crawl scope: same-origin (default) or allowlist.",
)
@click.option(
    "--allow-domain",
    "allow_domains",
    multiple=True,
    type=str,
    help="Authorize an additional domain when --scope allowlist is used (repeatable).",
)
@click.option("--allow-local", is_flag=True, default=False, help="Allow localhost/private IP URLs for local testing.")
@click.option("--pacing-ms", type=int, help="Delay between page navigations in milliseconds.")
@click.option("--max-tests", type=int, help="Maximum number of safe tests to execute.")
@click.option("--no-ai", is_flag=True, default=False, help="Disable AI test generation and run deterministic discovery only.")
@click.option("--discover-only", is_flag=True, default=False, help="Discover pages and candidates without executing tests.")
@click.option("--browser", "-b", "browser_channel", type=click.Choice(["chrome", "edge", "auto"], case_sensitive=False), help="Browser channel to launch.")
@click.option("--headless", is_flag=True, default=None, help="Run in headless mode (default is visible/headed).")
@click.option("--keep-open", is_flag=True, default=False, help="Keep browser open after scan completes.")
@click.pass_context
def scan_group(
    ctx: click.Context,
    url: Optional[str],
    max_pages: Optional[int],
    max_depth: Optional[int],
    timeout: Optional[int],
    scope: Optional[str],
    allow_domains: Tuple[str, ...],
    allow_local: bool,
    pacing_ms: Optional[int],
    max_tests: Optional[int],
    no_ai: bool,
    discover_only: bool,
    browser_channel: Optional[str],
    headless: Optional[bool],
    keep_open: bool,
) -> None:
    """Autonomous Scan: discover pages, identify candidate flows, and run safe tests."""
    if ctx.invoked_subcommand is not None:
        return

    if not url:
        click.echo("Usage: qa-bot scan --url <URL> [OPTIONS]")
        click.echo("Run 'qa-bot scan --help' for details.")
        return

    if not validate_url(url):
        raise click.BadParameter(f"'{url}' is not a valid HTTP or HTTPS URL.", param_hint="--url")

    app_cfg: QABotConfig = ctx.obj["config"]
    paths: AppPaths = ctx.obj["paths"]

    scan_cfg = app_cfg.scan.model_copy()
    if max_pages is not None:
        if max_pages < 1:
            raise click.BadParameter("must be >= 1.", param_hint="--max-pages")
        scan_cfg.max_pages = max_pages
    if max_depth is not None:
        if max_depth < 0:
            raise click.BadParameter("must be >= 0.", param_hint="--max-depth")
        scan_cfg.max_depth = max_depth
    if timeout is not None:
        if timeout < 5:
            raise click.BadParameter("must be >= 5 seconds.", param_hint="--timeout")
        scan_cfg.timeout_seconds = timeout
    if scope is not None:
        scan_cfg.scope = scope.lower()
    if pacing_ms is not None:
        if pacing_ms < 0:
            raise click.BadParameter("must be >= 0.", param_hint="--pacing-ms")
        scan_cfg.request_pacing_ms = pacing_ms
    if max_tests is not None:
        if max_tests < 0:
            raise click.BadParameter("must be >= 0.", param_hint="--max-tests")
        scan_cfg.max_tests = max_tests

    safety_cfg = app_cfg.safety.model_copy()
    merged_domains = list(safety_cfg.allowed_domains)
    for dom in allow_domains:
        cleaned = dom.strip()
        if cleaned and cleaned not in merged_domains:
            merged_domains.append(cleaned)
    safety_cfg.allowed_domains = merged_domains

    crawl_scope = CrawlScope(scan_cfg.scope)
    norm_start = normalize_url(url) or url
    ok, reason = validate_crawl_target(
        norm_start,
        start_url=norm_start,
        scope=crawl_scope,
        allowed_domains=safety_cfg.allowed_domains,
        allow_local=allow_local,
    )
    if not ok:
        raise click.ClickException(reason)

    browser_cfg = app_cfg.browser.model_copy()
    if browser_channel:
        browser_cfg.channel = browser_channel
    if headless is not None:
        browser_cfg.headless = headless

    click.echo(
        f"Autonomous Scan target: {norm_start} | Scope: {crawl_scope.value} | "
        f"Limits: max_pages={scan_cfg.max_pages}, max_depth={scan_cfg.max_depth}, timeout={scan_cfg.timeout_seconds}s"
    )

    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    engine = BrowserEngine(paths=paths, config=browser_cfg, run_id=reporter.run_id, reporter=reporter)
    orchestrator = AutonomousScanOrchestrator(
        engine=engine,
        reporter=reporter,
        scan_config=scan_cfg,
        safety_config=safety_cfg,
        ai_config=app_cfg.ai,
        approval_callback=_interactive_scan_approval,
        allow_local=allow_local,
        use_ai=not no_ai,
        execute_tests=False if discover_only else scan_cfg.execute_safe_tests,
    )

    summary = orchestrator.run(url=norm_start, scope=crawl_scope, keep_open=keep_open)

    verified_cnt = summary.reached.get("tests_verified", sum(1 for r in summary.test_results if r.status == ScanTestStatus.VERIFIED))
    approval_cnt = summary.reached.get("tests_requires_approval", sum(1 for r in summary.test_results if r.status == ScanTestStatus.REQUIRES_APPROVAL))
    failed_cnt = summary.reached.get("tests_failed", sum(1 for r in summary.test_results if r.status == ScanTestStatus.FAILED))
    uncertain_cnt = summary.reached.get("tests_uncertain", sum(1 for r in summary.test_results if r.status == ScanTestStatus.UNCERTAIN))
    executed_cnt = summary.reached.get(
        "tests_executed",
        sum(
            1 for r in summary.test_results
            if r.status in (ScanTestStatus.EXECUTED, ScanTestStatus.VERIFIED, ScanTestStatus.FAILED, ScanTestStatus.UNCERTAIN)
        ),
    )

    metrics = reporter.record.summary_metrics or {}
    ver_counts = metrics.get("verifications", {})

    click.echo(
        f"\nScan Status: {summary.status.value.upper()} | Stop Reason: {summary.stop_reason.value} | "
        f"Pages Visited: {summary.reached.get('pages_visited', 0)}/{summary.limits.get('max_pages', '?')} | "
        f"Out-of-Scope Links: {len(summary.out_of_scope_links)}"
    )
    click.echo(f"AI Generation: {summary.ai_status_message}")
    click.echo(
        f"Tests: {len(summary.generated_tests)} proposed | {executed_cnt} executed "
        f"({verified_cnt} verified, {failed_cnt} failed, {uncertain_cnt} uncertain) | "
        f"{approval_cnt} requiring approval"
    )
    click.echo(
        f"Steps: {metrics.get('total_steps', 0)} executed | "
        f"{ver_counts.get('verified', 0)} verified | "
        f"{ver_counts.get('failed', 0)} failed | "
        f"{ver_counts.get('uncertain', 0)} uncertain"
    )
    for fmt, rpath in summary.report_paths.items():
        click.echo(f"Report ({fmt.upper()}): {rpath}")

    if summary.status == RunStatus.INTERRUPTED:
        sys.exit(130)
    if summary.status == RunStatus.FAILED:
        sys.exit(1)

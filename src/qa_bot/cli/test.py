"""CLI command group for Task-Guided Testing."""

import sys
from typing import Optional, Tuple
from urllib.parse import urlparse
import click

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.exceptions import AIConfigurationError, SafetyPolicyError
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.ai.models import ProposedAction
from qa_bot.ai.provider import OpenRouterProvider
from qa_bot.browser.engine import BrowserEngine
from qa_bot.config.settings import QABotConfig
from qa_bot.core.status import RunStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.utils.formatting import validate_url


@click.group(name="test", invoke_without_command=True)
@click.option("--url", "-u", type=str, help="Target website URL.")
@click.option("--goal", "-g", type=str, help="Natural-language goal or test instructions for the agent.")
@click.option("--app", "-a", type=str, help="Target native Windows application name or path.")
@click.option("--model", "-m", type=str, help="Override OpenRouter model identifier.")
@click.option("--browser", "-b", "browser_channel", type=click.Choice(["chrome", "edge", "auto"], case_sensitive=False), help="Browser channel to launch.")
@click.option("--headless", is_flag=True, default=None, help="Run in headless mode (default is visible/headed).")
@click.option("--max-steps", type=int, help="Maximum agent steps (bounded by safety config).")
@click.option("--timeout", type=int, help="Maximum run timeout in seconds (bounded by safety config).")
@click.option("--allow-local", is_flag=True, default=False, help="Allow localhost/private IP URLs for local testing.")
@click.option(
    "--allow-domain",
    "allow_domains",
    multiple=True,
    type=str,
    help="Authorize an additional domain for cross-domain navigation (repeatable).",
)
@click.option("--keep-open", is_flag=True, default=False, help="Keep browser open after run completes.")
@click.pass_context
def test_group(
    ctx: click.Context,
    url: str | None,
    goal: str | None,
    app: str | None,
    model: Optional[str],
    browser_channel: Optional[str],
    headless: Optional[bool],
    max_steps: Optional[int],
    timeout: Optional[int],
    allow_local: bool,
    allow_domains: Tuple[str, ...],
    keep_open: bool,
) -> None:
    """Task-Guided Testing: execute natural-language goals and verify outcomes.

    Run directly with 'qa-bot test --url <URL> --goal <GOAL>' or via 'qa-bot test guided'.
    """
    if ctx.invoked_subcommand is not None:
        return

    if not url and not app:
        click.echo("Usage: qa-bot test --url <URL> --goal <GOAL> [OPTIONS]")
        click.echo("Run 'qa-bot test --help' or 'qa-bot test guided --help' for details.")
        return

    if url and not validate_url(url):
        raise click.BadParameter(f"'{url}' is not a valid HTTP or HTTPS URL.", param_hint="--url")

    if not goal:
        raise click.BadParameter("A natural-language goal is required when invoking test.", param_hint="--goal")

    if app and not url:
        raise click.ClickException("For Windows desktop apps, use 'qa-bot desktop test --goal <GOAL> --window-title <TITLE>'.")

    assert url is not None
    ctx.invoke(
        guided_test,
        url=url,
        goal=goal,
        model=model,
        browser_channel=browser_channel,
        headless=headless,
        max_steps=max_steps,
        timeout=timeout,
        allow_local=allow_local,
        allow_domains=allow_domains,
        keep_open=keep_open,
    )


def _interactive_approval(action: ProposedAction, reason: str) -> bool:
    """Prompt the user in PowerShell before executing a consequential action."""
    target = action.target.describe() if action.target else (action.url or "")
    click.echo(f"\n[APPROVAL REQUIRED] Action '{action.action.value}' on '{target}'")
    click.echo(f"  Reason: {reason}")
    click.echo(f"  Agent reasoning: {action.reasoning}")
    return click.confirm("Do you approve executing this consequential action?", default=False)


@test_group.command(name="guided")
@click.option("--url", "-u", required=True, type=str, help="Target website URL.")
@click.option("--goal", "-g", required=True, type=str, help="Natural-language testing goal.")
@click.option("--model", "-m", type=str, help="Override OpenRouter model identifier.")
@click.option("--browser", "-b", "browser_channel", type=click.Choice(["chrome", "edge", "auto"], case_sensitive=False), help="Browser channel to launch.")
@click.option("--headless", is_flag=True, default=None, help="Run in headless mode (default is visible/headed).")
@click.option("--max-steps", type=int, help="Maximum agent steps (bounded by safety config).")
@click.option("--timeout", type=int, help="Maximum run timeout in seconds (bounded by safety config).")
@click.option("--allow-local", is_flag=True, default=False, help="Allow localhost/private IP URLs for local testing.")
@click.option(
    "--allow-domain",
    "allow_domains",
    multiple=True,
    type=str,
    help="Authorize an additional domain for cross-domain navigation (repeatable).",
)
@click.option("--keep-open", is_flag=True, default=False, help="Keep browser open after run completes.")
@click.pass_context
def guided_test(
    ctx: click.Context,
    url: str,
    goal: str,
    model: Optional[str],
    browser_channel: Optional[str],
    headless: Optional[bool],
    max_steps: Optional[int],
    timeout: Optional[int],
    allow_local: bool,
    allow_domains: Tuple[str, ...],
    keep_open: bool,
) -> None:
    """Run AI-assisted Observe -> Plan -> Act -> Verify testing against a URL."""
    app_cfg: QABotConfig = ctx.obj["config"]
    paths: AppPaths = ctx.obj["paths"]

    safety_cfg = app_cfg.safety.model_copy()
    merged_domains = list(safety_cfg.allowed_domains)
    for dom in allow_domains:
        cleaned = dom.strip()
        if cleaned and cleaned not in merged_domains:
            merged_domains.append(cleaned)
    safety_cfg.allowed_domains = merged_domains

    try:
        validate_safe_url(
            url,
            initial_url=url,
            allowed_domains=safety_cfg.allowed_domains,
            allow_local=allow_local,
        )
    except SafetyPolicyError as exc:
        raise click.ClickException(str(exc)) from exc

    selected_model = model or app_cfg.ai.openrouter_model
    try:
        provider = OpenRouterProvider(
            api_key=app_cfg.ai.openrouter_api_key,
            model=selected_model,
            base_url=app_cfg.ai.openrouter_base_url,
            timeout_seconds=float(app_cfg.ai.openrouter_timeout_seconds),
        )
    except AIConfigurationError as exc:
        raise click.ClickException(str(exc)) from exc

    browser_cfg = app_cfg.browser.model_copy()
    if browser_channel:
        browser_cfg.channel = browser_channel
    if headless is not None:
        browser_cfg.headless = headless

    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    engine = BrowserEngine(paths=paths, config=browser_cfg, run_id=reporter.run_id, reporter=reporter)
    agent = TaskGuidedAgent(
        engine=engine,
        provider=provider,
        safety=safety_cfg,
        reporter=reporter,
        approval_callback=_interactive_approval,
        allow_local=allow_local,
    )

    init_host = (urlparse(url).hostname or "").lower()
    display_domains = ([init_host] if init_host else []) + [
        d for d in safety_cfg.allowed_domains if d.lower() != init_host
    ]
    click.echo(
        f"Task-Guided Test | Model: {selected_model} | "
        f"Allowed Domains: {', '.join(display_domains) or '(none)'} | Goal: {goal}"
    )
    result = agent.run(
        url=url,
        goal=goal,
        max_steps=max_steps,
        timeout_seconds=timeout,
        keep_open=keep_open,
    )

    click.echo(f"\nFinal Status: {result.status.value.upper()} | Steps: {result.steps_executed} | Verified Goal: {result.goal_verified}")
    if result.summary:
        click.echo(f"Summary:      {result.summary}")
    for fmt, rpath in result.report_paths.items():
        click.echo(f"Report ({fmt.upper()}): {rpath}")

    if result.status == RunStatus.INTERRUPTED:
        sys.exit(130)
    if result.status != RunStatus.COMPLETED:
        sys.exit(1)

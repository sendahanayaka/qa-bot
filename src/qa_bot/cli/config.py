"""CLI command group for viewing and managing QA Bot configuration."""

from pathlib import Path
import click

from qa_bot.config.settings import QABotConfig
from qa_bot.paths.manager import AppPaths
from qa_bot.utils.formatting import format_table

DEFAULT_TOML_TEMPLATE = """# QA Bot Configuration File
# Precedence: CLI options > Environment variables > Configuration file > Defaults

[general]
log_level = "INFO"

[browser]
# Headed visible execution by default as per QA Bot specifications
headless = false
channel = "chrome"
cdp_port = 9222
default_timeout_seconds = 30

[desktop]
backend = "uia"
action_delay_ms = 100

[ai]
# OpenRouter API key for LLM orchestrator (leave empty or set via QA_BOT_OPENROUTER_API_KEY env var)
# openrouter_api_key = "sk-or-v1-..."
openrouter_model = "anthropic/claude-3.5-sonnet"
openrouter_base_url = "https://openrouter.ai/api/v1"

[safety]
require_approval = true
max_steps_per_run = 50
timeout_seconds = 600
# allowed_domains = ["example.com", "myapp.local"]
# allowed_apps = ["notepad.exe", "calc.exe"]

[reports]
generate_html = true
generate_json = true
generate_csv = false
"""


@click.group(name="config")
def config_group() -> None:
    """Inspect and manage QA Bot configuration and application paths."""
    pass


@config_group.command(name="show")
@click.pass_context
def show_config(ctx: click.Context) -> None:
    """Display active configuration values and their origin sources."""
    config: QABotConfig = ctx.obj["config"]
    sources: dict = ctx.obj.get("sources", {})

    click.echo("QA Bot Active Configuration")
    click.echo("=" * 60)
    click.echo(f"Active config file: {config.config_path or '(None - using defaults / env)'}")
    click.echo(f"Data directory:     {config.data_dir or '(Default location)'}")
    click.echo(f"Log level:          {config.log_level} (source: {sources.get('log_level', 'default')})")

    click.echo("\n[browser]")
    click.echo(f"  headless:                {config.browser.headless}")
    click.echo(f"  channel:                 {config.browser.channel}")
    click.echo(f"  cdp_port:                {config.browser.cdp_port}")
    click.echo(f"  default_timeout_seconds: {config.browser.default_timeout_seconds}")

    click.echo("\n[desktop]")
    click.echo(f"  backend:                 {config.desktop.backend}")
    click.echo(f"  action_delay_ms:         {config.desktop.action_delay_ms}")

    click.echo("\n[ai]")
    key_display = "***set***" if config.ai.openrouter_api_key else "(not configured)"
    click.echo(f"  openrouter_api_key:      {key_display}")
    click.echo(f"  openrouter_model:        {config.ai.openrouter_model}")
    click.echo(f"  openrouter_base_url:     {config.ai.openrouter_base_url}")

    click.echo("\n[safety]")
    click.echo(f"  require_approval:        {config.safety.require_approval}")
    click.echo(f"  max_steps_per_run:       {config.safety.max_steps_per_run}")
    click.echo(f"  timeout_seconds:         {config.safety.timeout_seconds}")
    click.echo(f"  allowed_domains:         {config.safety.allowed_domains or '(any)'}")
    click.echo(f"  allowed_apps:            {config.safety.allowed_apps or '(any)'}")

    click.echo("\n[reports]")
    click.echo(f"  generate_html:           {config.reports.generate_html}")
    click.echo(f"  generate_json:           {config.reports.generate_json}")
    click.echo(f"  generate_csv:            {config.reports.generate_csv}")
    click.echo("=" * 60)


@config_group.command(name="paths")
@click.pass_context
def show_paths(ctx: click.Context) -> None:
    """Display centralized application paths and directory existence."""
    paths: AppPaths = ctx.obj["paths"]

    headers = ["Component", "Path", "Exists"]
    rows = [
        ["Base Data Directory", str(paths.base_dir), "Yes" if paths.base_dir.exists() else "No"],
        ["User Config Directory", str(paths.config_dir), "Yes" if paths.config_dir.exists() else "No"],
        ["Runs Directory", str(paths.runs_dir), "Yes" if paths.runs_dir.exists() else "No"],
        ["Reports Directory", str(paths.reports_dir), "Yes" if paths.reports_dir.exists() else "No"],
        ["Screenshots Directory", str(paths.screenshots_dir), "Yes" if paths.screenshots_dir.exists() else "No"],
        ["Logs Directory", str(paths.logs_dir), "Yes" if paths.logs_dir.exists() else "No"],
        ["Data Directory", str(paths.data_dir), "Yes" if paths.data_dir.exists() else "No"],
    ]
    click.echo("QA Bot Application Paths:")
    click.echo(format_table(headers, rows))


@config_group.command(name="init")
@click.option(
    "--path",
    "-p",
    type=click.Path(),
    default="qa_bot.toml",
    show_default=True,
    help="Target path for the new configuration file.",
)
@click.option("--force", "-f", is_flag=True, default=False, help="Overwrite existing configuration file.")
def init_config(path: str, force: bool) -> None:
    """Generate a starter qa_bot.toml configuration file."""
    target_path = Path(path).resolve()
    if target_path.exists() and not force:
        raise click.ClickException(f"File '{target_path}' already exists. Use --force to overwrite.")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(DEFAULT_TOML_TEMPLATE, encoding="utf-8")
    click.echo(f"Created configuration file at: {target_path}")

"""CLI entry point and command router for QA Bot."""

import sys
from typing import Optional
import click

from qa_bot import __app_name__, __version__
from qa_bot.cli.browser import browser_group
from qa_bot.cli.config import config_group
from qa_bot.cli.desktop import desktop_group
from qa_bot.cli.history import history_group
from qa_bot.cli.mcp_cmd import mcp_group
from qa_bot.cli.reports import reports_group
from qa_bot.cli.run import run_group
from qa_bot.cli.scan import scan_group
from qa_bot.cli.test import test_group
from qa_bot.cli.web_cmd import web_group
from qa_bot.cli.workflow import workflow_group
from qa_bot.config.loader import ConfigurationError, load_config
from qa_bot.logging.setup import setup_logging
from qa_bot.paths.manager import AppPaths


@click.group(
    name="qa-bot",
    help="QA Bot: Modular, AI-assisted computer automation and UI testing platform.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(version=__version__, prog_name=__app_name__)
@click.option(
    "--config",
    "-c",
    "config_path",
    type=click.Path(exists=False),
    help="Path to configuration file (TOML or JSON).",
)
@click.option(
    "--log-level",
    "-l",
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], case_sensitive=False),
    help="Override logging verbosity level.",
)
@click.option(
    "--data-dir",
    type=click.Path(exists=False),
    help="Override base data directory for runs, reports, and logs.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config_path: Optional[str],
    log_level: Optional[str],
    data_dir: Optional[str],
) -> None:
    """QA Bot root CLI command."""
    ctx.ensure_object(dict)

    # 1. Load configuration with CLI overrides
    cli_overrides = {}
    if log_level:
        cli_overrides["log_level"] = log_level.upper()
    if data_dir:
        cli_overrides["data_dir"] = data_dir

    try:
        config, sources = load_config(config_file_path=config_path, cli_overrides=cli_overrides)
    except ConfigurationError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    # 2. Initialize application paths
    paths = AppPaths(base_dir=config.data_dir)
    paths.ensure_directories()

    # 3. Setup logging with console + file output in AppPaths
    log_file = paths.get_log_file()
    logger = setup_logging(log_level=config.log_level, log_file=log_file)

    # 4. Store in context for subcommands
    ctx.obj["config"] = config
    ctx.obj["sources"] = sources
    ctx.obj["paths"] = paths
    ctx.obj["logger"] = logger


# Register command groups
cli.add_command(browser_group)
cli.add_command(desktop_group)
cli.add_command(scan_group)
cli.add_command(test_group)
cli.add_command(run_group)
cli.add_command(reports_group)
cli.add_command(history_group)
cli.add_command(workflow_group)
cli.add_command(mcp_group)
cli.add_command(web_group)
cli.add_command(config_group)


def main() -> None:
    """Console script entry point."""
    try:
        cli(obj={})
    except Exception as exc:
        click.echo(f"Fatal error: {exc}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

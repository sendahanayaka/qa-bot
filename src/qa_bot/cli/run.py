"""CLI command group for Workflow Replay (`qa-bot run --workflow ...`)."""

from pathlib import Path
from typing import Optional
import click

from qa_bot.cli.workflow import parse_workflow_params, replay_workflow_cmd
from qa_bot.paths.manager import AppPaths
from qa_bot.workflows.store import WorkflowStore


@click.group(name="run", invoke_without_command=True)
@click.option("--workflow", "-w", type=click.Path(exists=False), help="Path or ID of a recorded workflow.")
@click.option("--params", "-p", type=str, help="Parameters to pass to the workflow (key=val or JSON).")
@click.option("--allow-local", is_flag=True, help="Allow localhost/127.0.0.1 URLs.")
@click.option("--yes", is_flag=True, help="Auto-approve consequential steps.")
@click.pass_context
def run_group(
    ctx: click.Context,
    workflow: Optional[str],
    params: Optional[str],
    allow_local: bool,
    yes: bool,
) -> None:
    """Workflow Replay: run recorded workflows or automation templates."""
    if ctx.invoked_subcommand is not None:
        return

    if not workflow:
        click.echo("Usage: qa-bot run --workflow <FILE_OR_ID> [OPTIONS]")
        click.echo("Run 'qa-bot run --help' for details.")
        return

    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    store = WorkflowStore(paths.workflows_dir)
    try:
        store.load(workflow)
    except Exception as exc:
        raise click.BadParameter(str(exc), param_hint="--workflow") from exc

    ctx.invoke(
        replay_workflow_cmd,
        workflow_id=workflow,
        params=params,
        allow_local=allow_local,
        allow_domain=(),
        yes=yes,
        headless=None,
    )

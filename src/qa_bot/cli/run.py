"""CLI command group for Workflow Replay."""

from pathlib import Path
import click


@click.group(name="run", invoke_without_command=True)
@click.option("--workflow", "-w", type=click.Path(exists=False), help="Path to a recorded workflow definition file.")
@click.option("--params", "-p", type=str, help="Parameters to pass to the workflow (key=val or JSON).")
@click.pass_context
def run_group(ctx: click.Context, workflow: str | None, params: str | None) -> None:
    """Workflow Replay: run recorded workflows or automation templates.

    (Workflow Replay execution will be activated in later phases).
    """
    if ctx.invoked_subcommand is not None:
        return

    if not workflow:
        click.echo("Usage: qa-bot run --workflow <FILE> [OPTIONS]")
        click.echo("Run 'qa-bot run --help' for details.")
        return

    workflow_path = Path(workflow)
    if not workflow_path.is_file():
        raise click.BadParameter(f"Workflow file '{workflow}' does not exist.", param_hint="--workflow")

    click.echo(f"Workflow Replay target: {workflow_path.resolve()}")
    if params:
        click.echo(f"  Params: {params}")
    click.echo("\n[Notice] Workflow Replay is scheduled for implementation in later phases.")
    click.echo("Phase 1 provides the foundational CLI skeleton and data models.")

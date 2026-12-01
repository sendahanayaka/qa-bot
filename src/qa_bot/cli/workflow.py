"""CLI command group for workflow recording, templates, validation, and replay."""

import json
import sys
from typing import Any, Dict, Optional, Tuple
import click

from qa_bot.browser.engine import BrowserEngine
from qa_bot.config.settings import QABotConfig
from qa_bot.core.models import RunRecord
from qa_bot.core.status import EngineType, RunStatus
from qa_bot.desktop.engine import WindowsDesktopEngine
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.router.hybrid_router import HybridEngineRouter
from qa_bot.utils.formatting import format_table
from qa_bot.workflows.models import WorkflowStep
from qa_bot.workflows.recorder import WorkflowRecorder
from qa_bot.workflows.replayer import WorkflowReplayer
from qa_bot.workflows.store import WorkflowStore, WorkflowValidationError, validate_workflow_and_params


def parse_workflow_params(raw_params: Optional[str]) -> Dict[str, Any]:
    if not raw_params or not raw_params.strip():
        return {}
    txt = raw_params.strip()
    if txt.startswith("{"):
        parsed = json.loads(txt)
        if not isinstance(parsed, dict):
            raise click.ClickException("--params JSON must be an object.")
        return parsed
    result: Dict[str, Any] = {}
    for pair in txt.split(","):
        if "=" not in pair:
            raise click.ClickException(f"Invalid parameter '{pair}'; expected key=value or JSON object.")
        k, v = pair.split("=", 1)
        result[k.strip()] = v.strip()
    return result


def _interactive_replay_approval(step: WorkflowStep, target_desc: str) -> bool:
    click.echo(f"\n[APPROVAL REQUIRED] Workflow step {step.step_index}: {step.action} -> {target_desc}")
    return click.confirm("Approve and execute this step?", default=False)


def _interactive_intervention(step: WorkflowStep, reason: str) -> bool:
    click.echo(f"\n[INTERVENTION REQUIRED] Step {step.step_index} ({step.action}): {reason}")
    return click.confirm("Retry discovery / continue after manual adjustment?", default=False)


@click.group(name="workflow", help="Record, inspect, validate, and replay reusable workflows.")
def workflow_group() -> None:
    """Workflow recording and replay command group."""


@workflow_group.command(name="list")
@click.pass_context
def list_workflows_cmd(ctx: click.Context) -> None:
    """List saved workflows in the local workflows directory."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    items = WorkflowStore(paths.workflows_dir).list_workflows()
    if not items:
        click.echo("No saved workflows found.")
        return

    headers = ["Workflow ID", "Version", "Mode", "Steps", "Name"]
    rows = [
        [w.workflow_id, f"v{w.version}", w.target_mode.value, len(w.steps), w.name[:40]]
        for w in items
    ]
    click.echo(format_table(headers, rows))


@workflow_group.command(name="show")
@click.argument("workflow_id")
@click.pass_context
def show_workflow_cmd(ctx: click.Context, workflow_id: str) -> None:
    """Inspect a saved workflow definition and its steps."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        wf = WorkflowStore(paths.workflows_dir).load(workflow_id)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"Workflow ID: {wf.workflow_id} (v{wf.version}, schema {wf.schema_version})")
    click.echo(f"Name:        {wf.name}")
    click.echo(f"Mode:        {wf.target_mode.value}")
    if wf.description:
        click.echo(f"Description: {wf.description}")
    if wf.parameters:
        click.echo("Parameters:")
        for pname, pdef in wf.parameters.items():
            sens = " [SENSITIVE]" if pdef.sensitive else ""
            req = "required" if pdef.required else f"default={pdef.default!r}"
            click.echo(f"  - {pname} ({pdef.type}, {req}){sens}: {pdef.description}")
    click.echo(f"\nSteps ({len(wf.steps)}):")
    headers = ["#", "Engine", "Action", "Target / URL", "Expected Outcome"]
    rows = []
    for s in wf.steps:
        tgt = (
            s.url
            or (s.browser_target.describe() if s.browser_target else None)
            or (s.desktop_target.describe() if s.desktop_target else None)
            or s.key
            or "-"
        )
        rows.append([s.step_index, s.engine.value, s.action, str(tgt)[:36], s.expected_outcome[:36]])
    click.echo(format_table(headers, rows))


@workflow_group.command(name="validate")
@click.argument("workflow_id")
@click.option("--params", "-p", help="Workflow parameters (key=val,k2=v2 or JSON).")
@click.option("--allow-local", is_flag=True, help="Allow localhost/127.0.0.1 URLs.")
@click.option("--allow-domain", multiple=True, help="Allow specific external domains.")
@click.pass_context
def validate_workflow_cmd(
    ctx: click.Context,
    workflow_id: str,
    params: Optional[str],
    allow_local: bool,
    allow_domain: Tuple[str, ...],
) -> None:
    """Validate a workflow definition and parameters before replay."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        wf = WorkflowStore(paths.workflows_dir).load(workflow_id)
        parsed_params = parse_workflow_params(params)
        validate_workflow_and_params(
            wf,
            parsed_params,
            allow_local=allow_local,
            allowed_domains=list(allow_domain),
        )
    except (WorkflowValidationError, Exception) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"Workflow '{wf.workflow_id}' v{wf.version} is valid ({len(wf.steps)} steps).")


@workflow_group.command(name="record")
@click.option("--from-run", "run_id", required=True, help="Existing run_id to convert into a workflow template.")
@click.option("--name", required=True, help="Human-readable workflow name.")
@click.option("--id", "workflow_id", help="Optional custom workflow_id.")
@click.option("--description", default="", help="Optional workflow description.")
@click.pass_context
def record_workflow_cmd(
    ctx: click.Context,
    run_id: str,
    name: str,
    workflow_id: Optional[str],
    description: str,
) -> None:
    """Record a sanitized, parameterized workflow template from an existing run."""
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    try:
        run_json = paths.get_run_json_path(run_id)
        if not run_json.is_file():
            raise click.ClickException(f"Run '{run_id}' not found at {run_json}.")
        record = RunRecord.model_validate_json(run_json.read_text(encoding="utf-8"))
        wf = WorkflowRecorder.from_run_record(
            record,
            workflow_id=workflow_id,
            name=name,
            description=description,
        )
        saved_path = WorkflowStore(paths.workflows_dir).save(wf)
    except click.ClickException:
        raise
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"Saved workflow '{wf.workflow_id}' v{wf.version} ({len(wf.steps)} steps) -> {saved_path}")


@workflow_group.command(name="replay")
@click.argument("workflow_id")
@click.option("--params", "-p", help="Workflow parameters (key=val,k2=v2 or JSON).")
@click.option("--allow-local", is_flag=True, help="Allow localhost/127.0.0.1 URLs.")
@click.option("--allow-domain", multiple=True, help="Allow specific external domains.")
@click.option("--yes", is_flag=True, help="Auto-approve consequential steps.")
@click.option("--headless/--headed", default=None, help="Override browser headless mode.")
@click.pass_context
def replay_workflow_cmd(
    ctx: click.Context,
    workflow_id: str,
    params: Optional[str],
    allow_local: bool,
    allow_domain: Tuple[str, ...],
    yes: bool,
    headless: Optional[bool],
) -> None:
    """Safely replay a saved workflow with fresh semantic target discovery."""
    app_cfg: QABotConfig = ctx.obj.get("config", QABotConfig())
    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    store = WorkflowStore(paths.workflows_dir)

    try:
        wf = store.load(workflow_id)
        parsed_params = parse_workflow_params(params)
        safety_cfg = app_cfg.safety.model_copy()
        for dom in allow_domain:
            if dom not in safety_cfg.allowed_domains:
                safety_cfg.allowed_domains.append(dom)
        validate_workflow_and_params(
            wf,
            parsed_params,
            allow_local=allow_local,
            allowed_domains=safety_cfg.allowed_domains,
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    reporter = RunReporter(paths=paths, emit_terminal=True, reports_config=app_cfg.reports)
    needs_browser = any(s.engine == EngineType.CDP_BROWSER for s in wf.steps)
    needs_desktop = any(s.engine == EngineType.WINDOWS_DESKTOP for s in wf.steps)

    browser_engine: Optional[BrowserEngine] = None
    desktop_engine: Optional[WindowsDesktopEngine] = None
    if needs_browser:
        b_cfg = app_cfg.browser.model_copy()
        if headless is not None:
            b_cfg.headless = headless
        browser_engine = BrowserEngine(paths=paths, config=b_cfg, run_id=reporter.run_id, reporter=reporter)
        browser_engine.start(initial_url="about:blank")
    if needs_desktop:
        desktop_engine = WindowsDesktopEngine(
            paths=paths,
            config=app_cfg.desktop,
            run_id=reporter.run_id,
            reporter=reporter,
        )

    router = HybridEngineRouter(
        browser_engine=browser_engine,
        desktop_engine=desktop_engine,
        desktop_config=app_cfg.desktop,
        reporter=reporter,
    )
    replayer = WorkflowReplayer(
        reporter=reporter,
        safety=safety_cfg,
        browser_engine=browser_engine,
        desktop_engine=desktop_engine,
        router=router,
        approval_callback=(lambda _s, _t: True) if yes else _interactive_replay_approval,
        intervention_callback=(lambda _s, _r: False) if yes else _interactive_intervention,
        allow_local=allow_local,
    )

    try:
        result = replayer.replay(wf, parsed_params)
    finally:
        if browser_engine is not None:
            browser_engine.close(keep_open=False, run_status=result.status if "result" in locals() else RunStatus.FAILED)

    click.echo(
        f"\nReplay Status: {result.status.value.upper()} | Steps: {result.steps_executed}/{result.steps_total} | "
        f"Verified: {result.steps_verified}"
    )
    click.echo(f"Summary: {result.summary}")
    for fmt, rpath in result.report_paths.items():
        click.echo(f"Report ({fmt.upper()}): {rpath}")
    if result.status != RunStatus.COMPLETED:
        sys.exit(1)

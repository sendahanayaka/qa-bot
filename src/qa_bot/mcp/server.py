"""Lightweight MCP server exposing narrowly scoped QA Bot tools over shared services."""

import logging
import sys
from typing import Any, Dict, List, Literal, Optional

import anyio
from mcp.server.mcpserver import Context, MCPServer

from qa_bot import __version__
from qa_bot.logging.setup import setup_logging
from qa_bot.sdk.client import ProgressCallback, QABotClient
from qa_bot.sdk.models import (
    ScanRequest,
    SDKProgressEvent,
    TaskRequest,
    WorkflowReplayRequest,
)


def ensure_stdio_logging_to_stderr() -> None:
    """Redirect console log handlers to stderr so stdout stays clean for MCP JSON-RPC."""
    for logger_name in ("qa_bot", ""):
        lgr = logging.getLogger(logger_name)
        for handler in lgr.handlers:
            if isinstance(handler, logging.StreamHandler) and getattr(handler, "stream", None) is sys.stdout:
                handler.setStream(sys.stderr)


def _make_mcp_progress_bridge(ctx: Optional[Context]) -> Optional[ProgressCallback]:
    """Forward synchronous SDKProgressEvent callbacks to MCP Context.report_progress."""
    if ctx is None:
        return None

    def _cb(evt: SDKProgressEvent) -> None:
        if evt.progress is None:
            return
        try:
            anyio.from_thread.run(
                ctx.report_progress,
                evt.progress,
                evt.total,
                f"[{evt.stage}] {evt.message}",
            )
        except Exception:
            pass

    return _cb


def create_mcp_server(client: Optional[QABotClient] = None) -> MCPServer:
    """Create and configure the QA Bot MCPServer with 5 narrowly scoped tools."""
    sdk = client or QABotClient()
    mcp = MCPServer(
        name="qa-bot",
        instructions=(
            "QA Bot MCP server for bounded browser/Windows UI testing, autonomous scanning, "
            "workflow replay, run inspection, and report retrieval. All safety guardrails apply."
        ),
    )

    @mcp.tool(
        name="qa_bot_scan",
        description="Start a bounded Autonomous Website Scan and return structured run status and metrics.",
    )
    async def qa_bot_scan(
        url: str,
        max_pages: int = 10,
        max_depth: int = 2,
        timeout_seconds: int = 120,
        navigation_timeout_seconds: int = 20,
        scope: Literal["same-origin", "allowlist"] = "same-origin",
        allowed_domains: Optional[List[str]] = None,
        allow_local: bool = False,
        use_ai: bool = True,
        execute_tests: bool = True,
        max_tests: int = 15,
        headless: Optional[bool] = None,
        ctx: Optional[Context] = None,
    ) -> Dict[str, Any]:
        req = ScanRequest(
            url=url,
            max_pages=max_pages,
            max_depth=max_depth,
            timeout_seconds=timeout_seconds,
            navigation_timeout_seconds=navigation_timeout_seconds,
            scope=scope,
            allowed_domains=allowed_domains or [],
            allow_local=allow_local,
            use_ai=use_ai,
            execute_tests=execute_tests,
            max_tests=max_tests,
            headless=headless,
        )
        cb = _make_mcp_progress_bridge(ctx)
        res = await anyio.to_thread.run_sync(lambda: sdk.scan(req, progress_callback=cb))
        return res.model_dump(mode="json")

    @mcp.tool(
        name="qa_bot_execute_task",
        description="Execute a bounded browser or Windows desktop task using QA Bot's guarded agents.",
    )
    async def qa_bot_execute_task(
        goal: str,
        mode: Literal["browser", "desktop"] = "browser",
        url: Optional[str] = None,
        window_title: Optional[str] = None,
        window_handle: Optional[int] = None,
        max_steps: int = 15,
        timeout_seconds: int = 180,
        allowed_domains: Optional[List[str]] = None,
        allow_local: bool = False,
        headless: Optional[bool] = None,
        ctx: Optional[Context] = None,
    ) -> Dict[str, Any]:
        # MCP callers cannot bypass consequential approval policy; approve_consequential stays False
        req = TaskRequest(
            goal=goal,
            mode=mode,
            url=url,
            window_title=window_title,
            window_handle=window_handle,
            max_steps=max_steps,
            timeout_seconds=timeout_seconds,
            allowed_domains=allowed_domains or [],
            allow_local=allow_local,
            headless=headless,
            approve_consequential=False,
        )
        cb = _make_mcp_progress_bridge(ctx)
        res = await anyio.to_thread.run_sync(lambda: sdk.execute_task(req, progress_callback=cb))
        return res.model_dump(mode="json")

    @mcp.tool(
        name="qa_bot_inspect_run",
        description="Inspect an existing QA Bot run by run_id (status, steps, verifications, errors, retries, engines, evidence).",
    )
    async def qa_bot_inspect_run(run_id: str) -> Dict[str, Any]:
        res = await anyio.to_thread.run_sync(lambda: sdk.inspect_run(run_id))
        return res.model_dump(mode="json")

    @mcp.tool(
        name="qa_bot_get_report",
        description="Retrieve a sanitized report (json, html, or run) associated with a valid QA Bot run_id.",
    )
    async def qa_bot_get_report(
        run_id: str,
        report_format: Literal["json", "html", "run"] = "json",
    ) -> Dict[str, Any]:
        res = await anyio.to_thread.run_sync(lambda: sdk.get_report(run_id, report_format=report_format))
        return res.model_dump(mode="json")

    @mcp.tool(
        name="qa_bot_replay_workflow",
        description="Validate and safely replay a saved workflow by workflow_id with fresh semantic target discovery.",
    )
    async def qa_bot_replay_workflow(
        workflow_id: str,
        params: Optional[Dict[str, Any]] = None,
        allowed_domains: Optional[List[str]] = None,
        allow_local: bool = False,
        headless: Optional[bool] = None,
        timeout_seconds: Optional[int] = None,
        ctx: Optional[Context] = None,
    ) -> Dict[str, Any]:
        req = WorkflowReplayRequest(
            workflow_id=workflow_id,
            params=params or {},
            allowed_domains=allowed_domains or [],
            allow_local=allow_local,
            headless=headless,
            approve_consequential=False,
            timeout_seconds=timeout_seconds,
        )
        cb = _make_mcp_progress_bridge(ctx)
        res = await anyio.to_thread.run_sync(lambda: sdk.replay_workflow(req, progress_callback=cb))
        return res.model_dump(mode="json")

    return mcp


def main() -> None:
    """Run the QA Bot MCP server over stdio transport."""
    client = QABotClient()
    setup_logging(
        log_level=client.config.log_level,
        log_file=client.paths.get_log_file(),
        console=True,
        stream=sys.stderr,
    )
    ensure_stdio_logging_to_stderr()
    server = create_mcp_server(client=client)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()

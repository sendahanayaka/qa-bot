"""Optional CLI subcommand to start the QA Bot MCP server (lazy-loaded)."""

import click


@click.group(name="mcp", help="Model Context Protocol (MCP) server commands.")
def mcp_group() -> None:
    """MCP server command group."""


@mcp_group.command(name="serve")
@click.option(
    "--transport",
    type=click.Choice(["stdio", "streamable-http", "sse"], case_sensitive=False),
    default="stdio",
    show_default=True,
    help="MCP transport protocol.",
)
@click.pass_context
def serve_mcp_cmd(ctx: click.Context, transport: str) -> None:
    """Start the QA Bot MCP server."""
    import logging
    import sys

    from qa_bot.mcp.server import create_mcp_server, ensure_stdio_logging_to_stderr
    from qa_bot.sdk.client import QABotClient

    norm_transport = transport.lower()
    if norm_transport == "stdio":
        ensure_stdio_logging_to_stderr()

    app_cfg = ctx.obj.get("config")
    paths = ctx.obj.get("paths")
    sdk = QABotClient(config=app_cfg, paths=paths)
    server = create_mcp_server(client=sdk)
    logging.getLogger("qa_bot").info("Starting QA Bot MCP server (transport=%s)", norm_transport)
    server.run(transport=norm_transport)  # type: ignore[arg-type]

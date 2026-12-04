"""CLI command group for launching the QA Bot web dashboard backend."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click

from qa_bot.paths.manager import AppPaths


@click.group(name="web")
def web_group() -> None:
    """Web dashboard API server commands."""
    pass


@web_group.command(name="serve")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host address.")
@click.option("--port", default=8000, type=int, show_default=True, help="Bind port.")
@click.option(
    "--static-dir",
    type=click.Path(exists=False, file_okay=False, path_type=Path),
    default=None,
    help="Optional built frontend dist directory to serve alongside the API.",
)
@click.pass_context
def serve_web(ctx: click.Context, host: str, port: int, static_dir: Optional[Path]) -> None:
    """Start the FastAPI web dashboard server."""
    try:
        import uvicorn
    except ImportError as exc:
        raise click.ClickException(
            "FastAPI/Uvicorn not installed. Run: pip install fastapi 'uvicorn[standard]'"
        ) from exc

    from qa_bot.web.app import create_app

    paths: AppPaths = ctx.obj.get("paths", AppPaths())
    config = ctx.obj.get("config")
    app = create_app(paths=paths, config=config, static_dir=static_dir)
    click.echo(f"Starting QA Bot Dashboard API on http://{host}:{port}")
    uvicorn.run(app, host=host, port=port)

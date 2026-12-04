"""FastAPI application factory for the QA Bot dashboard backend."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from qa_bot.config.settings import QABotConfig
from qa_bot.paths.manager import AppPaths
from qa_bot.web.manager import ExecutionManager
from qa_bot.web.routes import create_router


def create_app(
    paths: Optional[AppPaths] = None,
    config: Optional[QABotConfig] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="QA Bot Dashboard API",
        version="0.1.0",
        description="Thin FastAPI backend operating QA Bot automation, history, reporting, and workflows.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["*"],
    )

    manager = ExecutionManager(paths=paths, config=config)
    app.state.execution_manager = manager
    app.include_router(create_router(manager))

    if static_dir and static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="frontend")

    return app

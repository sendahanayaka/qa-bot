"""CLI commands and interface for QA Bot."""

from typing import Any

__all__ = ["cli", "main"]


def __getattr__(name: str) -> Any:
    if name in ("cli", "main"):
        from qa_bot.cli import main as _main_mod

        return getattr(_main_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

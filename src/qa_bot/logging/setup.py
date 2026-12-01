"""Structured application logging for QA Bot.

Provides clean terminal output and comprehensive, timestamped file logging.
"""

import logging
from pathlib import Path
import sys
from typing import Any, Optional


class TerminalFormatter(logging.Formatter):
    """Clean, readable formatter for terminal console output."""

    def format(self, record: logging.LogRecord) -> str:
        # Use simple level prefixes for terminal readability
        level = record.levelname
        time_str = self.formatTime(record, "%H:%M:%S")
        msg = record.getMessage()
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            if msg[-1:] != "\n":
                msg = msg + "\n"
            msg = msg + record.exc_text
        return f"[{time_str}] [{level:5s}] {msg}"


def setup_logging(
    log_level: str = "INFO",
    log_file: Optional[Path | str] = None,
    console: bool = True,
    stream: Optional[Any] = None,
) -> logging.Logger:
    """Configure root logger for QA Bot with console and file handlers."""
    root_logger = logging.getLogger("qa_bot")

    # Map string log_level to int
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    root_logger.setLevel(numeric_level)

    # Avoid duplicate handlers if setup_logging is called multiple times
    root_logger.handlers.clear()

    # 1. Console Handler
    if console:
        console_handler = logging.StreamHandler(stream or sys.stdout)
        console_handler.setLevel(numeric_level)
        console_formatter = TerminalFormatter()
        console_handler.setFormatter(console_formatter)
        root_logger.addHandler(console_handler)

    # 2. File Handler (if log_file specified)
    if log_file:
        file_path = Path(log_file)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(file_path, encoding="utf-8")
        file_handler.setLevel(numeric_level)
        file_formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler.setFormatter(file_formatter)
        root_logger.addHandler(file_handler)

    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Return a logger child of the qa_bot root logger."""
    if name.startswith("qa_bot.") or name == "qa_bot":
        return logging.getLogger(name)
    return logging.getLogger(f"qa_bot.{name}")

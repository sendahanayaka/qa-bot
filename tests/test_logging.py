"""Tests for logging configuration and output."""

import logging
from qa_bot.logging.setup import get_logger, setup_logging


def test_setup_logging_console_and_file(tmp_path):
    log_file = tmp_path / "test_run.log"
    logger = setup_logging(log_level="DEBUG", log_file=log_file, console=True)

    assert logger.level == logging.DEBUG
    assert len(logger.handlers) >= 1

    child_logger = get_logger("test_module")
    child_logger.debug("Debug message for testing")
    child_logger.info("Info message for testing")

    # Flush handlers
    for h in logger.handlers:
        h.flush()

    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "Debug message for testing" in content
    assert "Info message for testing" in content
    assert "[DEBUG]" in content
    assert "[INFO]" in content

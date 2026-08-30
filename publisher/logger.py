"""Rich console output plus rotating file logging, shared across the whole app."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler

from publisher.config import LoggingSettings

console = Console()

_ROOT_LOGGER_NAME = "medium_publisher"
_configured = False


def setup_logging(
    log_dir: Path, level: str = "INFO", rotation: LoggingSettings | None = None
) -> logging.Logger:
    """Configure the shared root logger with a Rich console handler and a rotating file handler.

    Safe to call more than once; later calls are no-ops so CLI commands can call it
    unconditionally without duplicating handlers.
    """
    global _configured
    logger = logging.getLogger(_ROOT_LOGGER_NAME)
    if _configured:
        return logger

    log_dir.mkdir(parents=True, exist_ok=True)
    logger.setLevel(level.upper())

    # markup=False: log messages routinely embed raw CSS selectors like '[role="x"]',
    # which Rich's markup parser would otherwise try to interpret as styling tags and
    # silently mangle. Only direct console.print(...) calls use intentional markup.
    rich_handler = RichHandler(console=console, markup=False, rich_tracebacks=True, show_path=False)
    rich_handler.setLevel(level.upper())

    rotation = rotation or LoggingSettings()
    file_handler = RotatingFileHandler(
        log_dir / "publisher.log",
        maxBytes=rotation.max_bytes,
        backupCount=rotation.backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    )
    file_handler.setLevel(level.upper())

    logger.addHandler(rich_handler)
    logger.addHandler(file_handler)
    logger.propagate = False
    _configured = True
    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger of the shared 'medium_publisher' root logger."""
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")

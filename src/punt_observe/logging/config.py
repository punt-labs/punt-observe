"""Configure process-owned durable diagnostic sinks with dictConfig."""

from __future__ import annotations

import logging
import logging.config
import os
import sys
from enum import StrEnum
from pathlib import Path
from typing import Any, TextIO

from punt_observe._private_fs import PrivatePaths
from punt_observe.logging.append_log import AtomicAppendLog
from punt_observe.logging.formatter import RedactingFormatter
from punt_observe.logging.handler import PrivateFileHandler, RedactingStreamHandler

logger = logging.getLogger(__name__)

_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class Role(StrEnum):
    """Identify a process entry point's diagnostic role."""

    CLI = "cli"
    MCP = "mcp"
    HOOK = "hook"
    DAEMON = "daemon"
    WORKER = "worker"


class LoggingSetupError(OSError):
    """Report a durable sink whose startup permissions could not be secured."""


def configure_logging(
    tool: str,
    role: Role | str,
    *,
    stderr_level: str = "WARNING",
    level: str = "INFO",
    quiet: tuple[str, ...] = ("mcp", "httpx", "httpcore", "urllib3", "asyncio"),
) -> Path:
    """Replace diagnostic handlers and return the private durable log path.

    Raises:
        ValueError: The tool, role or logging level is invalid.
        LoggingSetupError: Startup cannot establish private sink permissions.
    """
    role = Role(role)
    path = _private_log(tool)

    startup_handlers: dict[str, logging.Handler] = {}

    def make_file_handler(path: Path) -> PrivateFileHandler:
        handler = PrivateFileHandler(AtomicAppendLog(path))
        startup_handlers["file"] = handler
        return handler

    def make_stderr_handler(stream: TextIO) -> RedactingStreamHandler:
        handler = RedactingStreamHandler(stream)
        startup_handlers["stderr"] = handler
        return handler

    handlers: dict[str, Any] = {
        "file": {
            "()": make_file_handler,
            "path": path,
            "level": level,
            "formatter": "standard",
        }
    }
    if sys.stderr is not None:
        handlers["stderr"] = {
            "()": make_stderr_handler,
            "stream": "ext://sys.stderr",
            "level": stderr_level,
            "formatter": "standard",
        }
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "standard": {
                    "()": RedactingFormatter,
                    "format": _FORMAT,
                    "datefmt": _DATE_FORMAT,
                }
            },
            "handlers": handlers,
            "loggers": {name: {"level": "WARNING"} for name in quiet},
            "root": {"level": "DEBUG", "handlers": list(handlers)},
        }
    )
    _install_last_resort()
    _record_startup(role, startup_handlers)
    return path


def _private_log(tool: str) -> Path:
    """Return the tool's log path once it and its rotations are private."""
    path = PrivatePaths.root(tool) / "logs" / f"{tool}.log"
    try:
        PrivatePaths(path).secure()
        if AtomicAppendLog(path).tighten_existing():
            raise OSError("cannot tighten existing diagnostic files")
    except OSError as exc:
        raise LoggingSetupError("cannot establish private diagnostic sink") from exc
    return path


def _install_last_resort() -> None:
    """Redact the records logging writes when no handler is configured."""
    fallback: logging.Handler = (
        RedactingStreamHandler(sys.stderr)
        if sys.stderr is not None
        else logging.NullHandler()
    )
    fallback.setLevel(logging.WARNING)
    fallback.setFormatter(RedactingFormatter(_FORMAT, _DATE_FORMAT))
    logging.lastResort = fallback


def _record_startup(role: Role, handlers: dict[str, logging.Handler]) -> None:
    """Note the configuration in the file, and on stderr only if it wants INFO."""
    startup = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        0,
        "Configured %s diagnostics (pid=%d)",
        (role, os.getpid()),
        None,
    )
    handlers["file"].handle(startup)
    stderr_handler = handlers.get("stderr")
    if stderr_handler is not None and startup.levelno >= stderr_handler.level:
        stderr_handler.handle(startup)

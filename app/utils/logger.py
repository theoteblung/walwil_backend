"""
app/utils/logger.py
====================
Central logging setup. Every module gets a logger via `get_logger(__name__)`
so that debug reports in the terminal are consistent and tagged with the
module they came from. This is the "debugging report in terminal" requirement.

Usage:
    from app.utils.logger import get_logger
    log = get_logger(__name__)
    log.info("something happened")
    log.error("a function broke", exc_info=True)   # prints full traceback
"""

import logging
import sys

# ANSI colors so different severities are easy to spot in the terminal.
_COLORS = {
    "DEBUG": "\033[36m",     # cyan
    "INFO": "\033[32m",      # green
    "WARNING": "\033[33m",   # yellow
    "ERROR": "\033[31m",     # red
    "CRITICAL": "\033[41m",  # red background
}
_RESET = "\033[0m"


class _ColorFormatter(logging.Formatter):
    """Adds color to the level name only."""

    def format(self, record: logging.LogRecord) -> str:
        color = _COLORS.get(record.levelname, "")
        record.levelname_colored = f"{color}{record.levelname:<8}{_RESET}"
        return super().format(record)


_CONFIGURED = False


def configure_root_logger(level: str = "DEBUG") -> None:
    """Call once at startup to set the global log level + format."""
    global _CONFIGURED
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        _ColorFormatter(
            "%(asctime)s | %(levelname_colored)s | %(name)s:%(lineno)d | %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.DEBUG))
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger. Configures root on first use."""
    if not _CONFIGURED:
        configure_root_logger()
    return logging.getLogger(name)

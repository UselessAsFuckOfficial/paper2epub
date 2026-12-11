"""Rotating progress log, so a build can be traced after the fact.

Library users get silence by default (a ``NullHandler`` is attached); call
:func:`configure_logging` to opt in. The CLI does that for every build.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from .config import LogConfig

LOGGER_NAME = "paper2epub"
FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
DATEFMT = "%Y-%m-%dT%H:%M:%S"

_root = logging.getLogger(LOGGER_NAME)
_root.setLevel(logging.INFO)
_root.propagate = False
_root.addHandler(logging.NullHandler())


def get_logger(name: str = "") -> logging.Logger:
    """Return the package logger, or a child of it."""
    return _root if not name else _root.getChild(name)


def configure_logging(
    config: LogConfig,
    *,
    verbose: bool = False,
    console: bool | None = None,
) -> Path | None:
    """(Re)configure the package logger and return the resolved log path, if any.

    ``verbose`` lowers the threshold to DEBUG. ``console`` overrides
    ``config.console``; when left as ``None`` the config decides, except that
    verbose mode always mirrors to stderr.
    """
    for handler in list(_root.handlers):
        _root.removeHandler(handler)
        handler.close()
    _root.addHandler(logging.NullHandler())

    level = logging.DEBUG if verbose else getattr(logging, config.level.strip().upper())
    _root.setLevel(level)

    path: Path | None = None
    if config.enabled and config.file.strip():
        path = Path(config.file).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            path,
            maxBytes=config.max_bytes,
            backupCount=config.backups,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(logging.Formatter(FORMAT, DATEFMT))
        _root.addHandler(file_handler)

    show_console = (config.console or verbose) if console is None else console
    if verbose:
        show_console = True
    if show_console:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(level)
        stream_handler.setFormatter(logging.Formatter(FORMAT, DATEFMT))
        _root.addHandler(stream_handler)

    return path

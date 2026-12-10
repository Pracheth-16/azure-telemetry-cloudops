"""Logging configuration shared by every command.

Logs go to stderr so that command output on stdout (tables, JSON) stays clean
and can be piped into other tools.
"""

from __future__ import annotations

import logging
import os
import sys

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def configure_logging(level: str | None = None) -> None:
    chosen = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    if chosen not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        chosen = "INFO"
    logging.basicConfig(
        level=chosen,
        format=LOG_FORMAT,
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        stream=sys.stderr,
        force=True,
    )

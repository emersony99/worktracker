"""Rotating file logger shared by every component. Pure stdlib."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEFAULT_LOG = "~/.worktracker/worktracker.log"


def get_logger(name: str = "worktracker", logfile: str = DEFAULT_LOG,
               level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:                       # already configured
        return logger
    logger.setLevel(level)
    p = Path(logfile).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(str(p), maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    return logger

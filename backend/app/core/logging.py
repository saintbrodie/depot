"""Structured application logging kept separate from asset libraries."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


class _QuietAccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn supplies these access log fields before formatting the message.
        if record.levelno != logging.INFO or not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        _, method, _, _, status = record.args
        return not (
            method in ("GET", "HEAD")
            and isinstance(status, int)
            and (200 <= status < 300 or status == 304)
        )


_quiet_access_log_filter = _QuietAccessLogFilter()


def setup_logging(logs_dir: Path, debug: bool = False) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if debug else logging.INFO

    root = logging.getLogger()
    root.setLevel(level)

    access_logger = logging.getLogger("uvicorn.access")
    if debug:
        access_logger.removeFilter(_quiet_access_log_filter)
    else:
        access_logger.addFilter(_quiet_access_log_filter)

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Avoid duplicating handlers on reload
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root.handlers):
        console = logging.StreamHandler()
        console.setLevel(level)
        console.setFormatter(fmt)
        root.addHandler(console)

    log_file = logs_dir / "depot.log"
    if not any(isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == log_file.resolve() for h in root.handlers):
        fh = RotatingFileHandler(
            log_file,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fh.setLevel(level)
        fh.setFormatter(fmt)
        root.addHandler(fh)

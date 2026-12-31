"""A file whose age says whether the worker still goes round, for the health check of its container."""

import time
from pathlib import Path

from copilot.worker.constants import STALE_AFTER_S


def beat(file: Path) -> None:
    """Say that the worker is alive. A database that is away does not count against it."""
    file.touch()


def is_alive(file: Path) -> bool:
    """Whether the last beat is recent."""
    try:
        return time.time() - file.stat().st_mtime < STALE_AFTER_S
    except OSError:
        return False

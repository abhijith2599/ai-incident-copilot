"""Locating the repository."""

from pathlib import Path

from fault_injector.constants import COMPOSE_FILE
from fault_injector.errors import InjectorError


def find_repo_root(start: Path) -> Path:
    """Return the closest directory at or above `start` that holds the compose file and `evals/`."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / COMPOSE_FILE).is_file() and (folder / "evals").is_dir():
            return folder
    raise InjectorError(f"{start} is not inside the repository; pass --repo-root")

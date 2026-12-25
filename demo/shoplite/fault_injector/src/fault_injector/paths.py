"""Locating the repository, and the state every checkout on this machine shares."""

import os
from pathlib import Path

from fault_injector.constants import COMPOSE_FILE, DEPLOY_REPO_DIR, GROUND_TRUTH_DIR, STATE_DIR
from fault_injector.errors import InjectorError
from fault_injector.processes import run

GIT_TIMEOUT_S = 15


def find_repo_root(start: Path) -> Path:
    """Return the closest directory at or above `start` that holds the compose file and `evals/`."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / COMPOSE_FILE).is_file() and (folder / "evals").is_dir():
            return folder
    raise InjectorError(f"{start} is not inside the repository; pass --repo-root")


def main_checkout(root: Path) -> Path:
    """Return the checkout that owns the git directory; for a linked worktree that is another folder.

    There is one ShopLite stack per machine, so its state has to be in one place too.
    """
    # Inside a git hook, GIT_DIR and friends would answer for another repository.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    return Path(run(command, env, GIT_TIMEOUT_S).strip()).parent


def state_dir(root: Path) -> Path:
    """Return the shared folder with the runtime env, the lock and the open incidents."""
    return main_checkout(root) / STATE_DIR


def deploy_repo_dir(root: Path) -> Path:
    """Return the shared release history; the copilot's `deploy_repo` setting has the same default."""
    return main_checkout(root) / DEPLOY_REPO_DIR


def record_path(root: Path, incident_id: str) -> Path:
    """Return where the ground truth of an incident belongs."""
    return root / GROUND_TRUTH_DIR / f"{incident_id}.json"

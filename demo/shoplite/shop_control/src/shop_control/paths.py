"""Locating the repository, and what every checkout on this machine shares."""

import os
from pathlib import Path

from shop_control.constants import COMPOSE_FILE, DEPLOY_REPO_DIR
from shop_control.errors import ShopError
from shop_control.processes import run

GIT_TIMEOUT_S = 15


def find_repo_root(start: Path) -> Path:
    """Return the closest directory at or above `start` that holds the compose file and `evals/`."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / COMPOSE_FILE).is_file() and (folder / "evals").is_dir():
            return folder
    raise ShopError(f"{start} is not inside the repository; pass --repo-root")


def main_checkout(root: Path) -> Path:
    """Return the checkout that owns the git directory; for a linked worktree that is another folder.

    There is one ShopLite stack per machine, so its state has to be in one place too.
    """
    # Inside a git hook, GIT_DIR and friends would answer for another repository.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    return Path(run(command, env, GIT_TIMEOUT_S).strip()).parent


def deploy_repo_dir(root: Path) -> Path:
    """Return the shared release history; the copilot's `deploy_repo` setting has the same default."""
    return main_checkout(root) / DEPLOY_REPO_DIR

"""Git commands on the deploy repo, with the same result on every machine."""

import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from fault_injector.errors import InjectorError
from fault_injector.processes import run

TIMEOUT_S = 30
# The agent reads this history, so it must not carry the operator's name.
AUTHOR_NAME = "shoplite-dev"
AUTHOR_EMAIL = "dev@shoplite.example"
# Line endings and file modes would otherwise depend on the machine, and so would every commit id.
SETTINGS = (
    "core.autocrlf=false",
    "core.fileMode=false",
    "core.excludesFile=",
    "core.attributesFile=",
    "gc.auto=0",
    "maintenance.auto=false",
)


def _environment(at: datetime | None, extra: Mapping[str, str]) -> dict[str, str]:
    """Ignore the user's git config, hooks and templates, and the variables a git hook sets."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": AUTHOR_NAME, f"GIT_{role}_EMAIL": AUTHOR_EMAIL}
        if at is not None:
            env[f"GIT_{role}_DATE"] = f"{int(at.timestamp())} +0000"
    return env | dict(extra)


class GitRepo:
    """One repository, addressed explicitly so that git never falls back to a surrounding one."""

    def __init__(self, path: Path) -> None:
        """Use the repository at `path`, which need not exist yet."""
        self.path = path

    def exists(self) -> bool:
        """True once the repository has been created."""
        return (self.path / ".git").is_dir()

    def init(self) -> None:
        """Create the repository without the user's hooks or templates."""
        self.path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "--template=", "--initial-branch=main", "--object-format=sha1")

    def git(self, *args: str, at: datetime | None = None, extra_env: Mapping[str, str] | None = None) -> str:
        """Run a git command; `at` becomes the author and committer date."""
        location = ["--git-dir", str(self.path / ".git"), "--work-tree", str(self.path)]
        options = [option for setting in SETTINGS for option in ("-c", setting)]
        command = ["git", "--no-pager", *location, *options, *args]
        try:
            return run(command, _environment(at, extra_env or {}), TIMEOUT_S, cwd=self.path)
        except InjectorError as exc:
            raise InjectorError(f"deploy repo, git {args[0]}: {exc}") from exc

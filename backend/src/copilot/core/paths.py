"""Repository locations that must stay out of the copilot's reach, and path containment helpers.

Comparisons ignore case because Windows and macOS file systems do.
"""

from pathlib import Path, PurePath
from typing import Final

# Scoring data, case names and injection times: whoever reads these can answer an eval without investigating.
ANSWER_DIRS: Final = ("evals", "backend/data")
# Live fault state written by the fault injector.
FAULT_STATE_DIR: Final = "data/shoplite-runtime"
# The settings that differ from the shop's defaults, which show an injected fault, and the Toxiproxy token.
SHOP_CONTROL_DIR: Final = "data/shoplite-control"
# The deploy history the agent may read. Like the fault state, there is one per machine.
DEPLOY_REPO_DIR: Final = "data/shoplite-deploy-repo"
# Signs the tokens of the tool server, so it decides who may read what. One key pair per machine.
MCP_KEY_DIR: Final = "data/mcp-keys"
# Holds the public key alone, so that a container can be given the folder.
MCP_PUBLIC_KEY_DIR: Final = f"{MCP_KEY_DIR}/public"

# The passwords of the database logins. Like the keys, one set per machine.
DATABASE_LOGIN_DIR: Final = "data/database-logins"
# The token of the webhook alone, so that Alertmanager and the api can be given the folder. One per machine.
WEBHOOK_TOKEN_DIR: Final = "data/webhook-token"  # noqa: S105  a folder


def path_parts(path: PurePath) -> tuple[str, ...]:
    """Return the case-folded components of a path."""
    return tuple(part.casefold() for part in path.parts)


def is_same_branch(first: PurePath, second: PurePath) -> bool:
    """True when the paths are equal or one contains the other. Both must already be absolute."""
    return all(a == b for a, b in zip(path_parts(first), path_parts(second), strict=False))


def main_checkout(root: Path) -> Path:
    """Return the checkout that owns the git directory: `root` itself, unless it is a linked worktree.

    The ShopLite stack is shared by every worktree of a machine, so its state lives below the main checkout.
    Reads git's own pointer files, because images have no git.
    """
    pointer = root / ".git"
    if not pointer.is_file():
        return root
    git_dir = root / pointer.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
    common = git_dir / "commondir"
    if not common.is_file():
        return root
    return (git_dir / common.read_text(encoding="utf-8").strip()).resolve().parent


def protected_paths(root: Path, *relative: str) -> list[tuple[str, Path]]:
    """Return `(name, absolute path)` of each location, in this checkout and in the main one."""
    roots = dict.fromkeys((root.resolve(), main_checkout(root).resolve()))
    return [(name, (base / name).resolve()) for base in roots for name in relative]

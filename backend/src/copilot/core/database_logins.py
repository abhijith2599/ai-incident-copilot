"""The database logins of the processes, and where a laptop keeps their passwords.

`scripts/setup_database_logins.py` makes the files. Before it was run there are none: the owner then has the
password of a fresh checkout, and the other logins cannot be used.
"""

from enum import StrEnum
from pathlib import Path
from typing import Final
from urllib.parse import quote

OWNER: Final = "copilot"  # owns the tables: migrations, commands and tests
INITIAL_OWNER_PASSWORD: Final = "copilot"  # noqa: S105  of a fresh database on the loopback only
COMPOSE_ENV_NAME: Final = "compose.env"


class DatabaseLogin(StrEnum):
    """One per process. What each may do is in the migrations."""

    API = "copilot_api"
    WORKER = "copilot_worker"
    EXECUTOR = "copilot_executor"
    MCP = "copilot_mcp"


def password_file(folder: Path, login: str) -> Path:
    """The file that holds the password of one login and nothing else."""
    return folder / f"{login}.password"


def read_password(folder: Path, login: str) -> str | None:
    """The password of a login, or None before the set-up."""
    path = password_file(folder, login)
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def database_url(login: str, password: str, address: str) -> str:
    """The URL of the project's database for one login; `address` is `host:port`."""
    return f"postgresql+asyncpg://{login}:{quote(password, safe='')}@{address}/copilot"

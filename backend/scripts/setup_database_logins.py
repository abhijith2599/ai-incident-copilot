"""Give every process its own database login, and the owner a password that nobody can guess.

Usage: uv run --directory backend python -m scripts.setup_database_logins
Postgres must be running. Passwords are made once and kept in data/database-logins/, so the command can be run
again at any time: it then sets the same ones, and takes away what somebody gave a login by hand. The folder
is closed to other accounts of the computer. No password is printed. Exit codes: 0 done, 1 not done.
"""

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from shop_control.errors import BusyError
from shop_control.locking import exclusive_lock
from sqlalchemy import URL, make_url, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from copilot.core.config import get_settings
from copilot.core.database_logins import (
    COMPOSE_ENV_NAME,
    INITIAL_OWNER_PASSWORD,
    DatabaseLogin,
    database_url,
    password_file,
    read_password,
)
from scripts.private_folder import OpenFolderError, ensure_private_folder

EXIT_FAILED: Final = 1
_IN_COMPOSE: Final = "postgres:5432"
_CONNECT_SECONDS: Final = 10
_ROLE_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,62}")
_SCRAM_ROUNDS: Final = 4096
_REFUSED: Final = "28P01"  # the SQLSTATE of a wrong password
# What a login never has, also if somebody gave it by hand.
# The limit leaves room for the pool of a process (15) and a restart; the server takes 100 in all.
_LIMITS: Final = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 25"
# A process that hangs must not hold the row of an incident against the others. The audit log of the tool
# server has its own, shorter deadline.
_TIMEOUTS: Final = {"lock_timeout": "10s", "idle_in_transaction_session_timeout": "30s"}
_WITH_TIMEOUTS: Final = frozenset({DatabaseLogin.API, DatabaseLogin.WORKER, DatabaseLogin.EXECUTOR})
# Statements that undo memberships in both directions and settings, those for one database included.
_CLEAN_UP: Final = """
SELECT format('REVOKE %I FROM %I GRANTED BY %I CASCADE',
    pg_get_userbyid(roleid), pg_get_userbyid(member), pg_get_userbyid(grantor))
FROM pg_auth_members WHERE :name IN (pg_get_userbyid(roleid), pg_get_userbyid(member))
UNION ALL
SELECT CASE WHEN datname IS NULL THEN format('ALTER ROLE %I RESET ALL', rolname)
    ELSE format('ALTER ROLE %I IN DATABASE %I RESET ALL', rolname, datname) END
FROM pg_db_role_setting JOIN pg_roles ON pg_roles.oid = setrole
LEFT JOIN pg_database ON pg_database.oid = setdatabase
WHERE rolname = :name
"""
_LOCK_NAME: Final = "setup.lock"
_COMMAND: Final = (
    "docker compose --env-file .env --env-file data/database-logins/compose.env -f infra/compose.yaml"
)
DONE: Final = f"""The database logins are set up. Their passwords are in {{folder}}.
Restart what still uses the old password, from the root of the repository:
    {_COMMAND} --profile core up -d --wait
Use both --env-file with every later compose command for `core`."""
OWN_URL: Final = (
    "DATABASE_URL is set in .env or the environment and may hold the old password: remove it there."
)
NO_ANSWER: Final = "The database at {place} does not answer ({error}). Nothing was changed."
NO_ENTRY: Final = """The database at {place} takes no known password of {owner}. Nothing was changed.
If data/database-logins/ was lost, set the first password again and repeat this command:
    docker exec copilot-postgres-1 psql -U copilot -c "ALTER ROLE copilot PASSWORD 'copilot'" """


BUSY: Final = "Another set-up is running. Nothing was changed."


class SetupFailedError(Exception):
    """Nothing or not everything was done; the text says what to do."""


def scram_verifier(password: str, salt: bytes) -> str:
    """What Postgres stores for a password.

    Made here, because the server writes a failing statement to its log, and so would log a plain password.
    """
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, _SCRAM_ROUNDS)
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    stored, server = hashlib.sha256(client_key).digest(), hmac.digest(salted, b"Server Key", "sha256")
    encoded = [base64.b64encode(part).decode("ascii") for part in (salt, stored, server)]
    return f"SCRAM-SHA-256${_SCRAM_ROUNDS}:{encoded[0]}${encoded[1]}:{encoded[2]}"


def write_secret(path: Path, content: str) -> None:
    """Replace a file as a whole. On Windows its rights are those of the folder, elsewhere its own."""
    descriptor, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    draft = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


async def set_up(url: URL, folder: Path, logins: Mapping[DatabaseLogin, str]) -> None:
    """Give the owner in `url` and every login (its name on the server) its password.

    Raises:
        SetupFailedError: The database cannot be reached or entered, or the folder is open or in use.
    """
    with _own_folder(folder):
        await _set_up(url, folder, logins)


@contextmanager
def _own_folder(folder: Path) -> Iterator[None]:
    try:
        ensure_private_folder(folder)
        lock = folder / _LOCK_NAME
        lock.touch(mode=0o600)  # else the next run would find a file that is open to others
        with exclusive_lock(lock):
            yield
    except OpenFolderError as error:
        raise SetupFailedError(str(error)) from None
    except BusyError:
        raise SetupFailedError(BUSY) from None


async def _set_up(url: URL, folder: Path, logins: Mapping[DatabaseLogin, str]) -> None:
    owner = url.username or ""
    engine = await _enter(url, folder)
    try:
        # The files come first: a password that is set and not kept would lock everybody out. The owner's is
        # the last one, because from then on every command uses it.
        passwords = {name: _keep_password(folder, name) for name in (*logins.values(), owner)}
        await _apply(engine, passwords, {logins[login] for login in _WITH_TIMEOUTS}, owner)
    finally:
        await engine.dispose()
    write_secret(folder / COMPOSE_ENV_NAME, compose_env(owner, logins, passwords))


def _keep_password(folder: Path, name: str) -> str:
    password = read_password(folder, name)
    if not password:
        password = secrets.token_urlsafe(32)
        write_secret(password_file(folder, name), f"{password}\n")
    return password


async def _enter(url: URL, folder: Path) -> AsyncEngine:
    """Connect as the owner, whose password was changed already or not."""
    known = (url.password, read_password(folder, url.username or ""), INITIAL_OWNER_PASSWORD)
    place = f"{url.host}:{url.port}"
    for password in dict.fromkeys(str(item) for item in known if item):
        engine = create_async_engine(url.set(password=password), connect_args={"timeout": _CONNECT_SECONDS})
        try:
            async with engine.connect():
                return engine
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            await engine.dispose()
            if isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) == _REFUSED:
                continue
            raise SetupFailedError(NO_ANSWER.format(place=place, error=type(error).__name__)) from None
    raise SetupFailedError(NO_ENTRY.format(place=place, owner=url.username))


async def _apply(
    engine: AsyncEngine, passwords: Mapping[str, str], with_timeouts: set[str], owner: str
) -> None:
    for name in passwords:
        if not _ROLE_NAME.fullmatch(name):
            raise SetupFailedError(f"{name!r} is no name for a login")
    async with engine.begin() as connection:
        for name, password in passwords.items():
            verifier = scram_verifier(password, secrets.token_bytes(16))
            if name != owner:
                await _limit(connection, name, _TIMEOUTS if name in with_timeouts else {})
            await connection.exec_driver_sql(f"ALTER ROLE {name} PASSWORD '{verifier}'")


async def _limit(connection: AsyncConnection, name: str, settings: Mapping[str, str]) -> None:
    """Create the login if it is missing, and leave it with nothing but what the migrations grant."""
    known = text("SELECT count(*) FROM pg_roles WHERE rolname = :name")
    if not (await connection.execute(known, {"name": name})).scalar_one():
        await connection.exec_driver_sql(f"CREATE ROLE {name}")
    for statement in (await connection.execute(text(_CLEAN_UP), {"name": name})).scalars().all():
        await connection.exec_driver_sql(statement)
    await connection.exec_driver_sql(f"ALTER ROLE {name} WITH LOGIN {_LIMITS}")
    for setting, value in settings.items():
        await connection.exec_driver_sql(f"ALTER ROLE {name} SET {setting} = '{value}'")


def compose_env(owner: str, logins: Mapping[DatabaseLogin, str], passwords: Mapping[str, str]) -> str:
    """The variables of infra/compose.yaml. The executor runs outside of it and reads its own file."""

    def url(name: str) -> str:
        return database_url(name, passwords[name], _IN_COMPOSE)

    values = {
        "COPILOT_OWNER_PASSWORD": passwords[owner],
        "COPILOT_OWNER_DATABASE_URL": url(owner),
        "COPILOT_API_DATABASE_URL": url(logins[DatabaseLogin.API]),
        "COPILOT_WORKER_DATABASE_URL": url(logins[DatabaseLogin.WORKER]),
        "MCP_DATABASE_URL": url(logins[DatabaseLogin.MCP]),
    }
    return "".join(f"{name}={value}\n" for name, value in values.items())


def main(argv: Sequence[str]) -> int:
    """Run the set-up; return the process exit code."""
    if argv:
        print(__doc__)
        return 0 if set(argv) <= {"-h", "--help"} else EXIT_FAILED
    settings = get_settings()
    folder = settings.database_login_dir
    try:
        asyncio.run(
            set_up(
                make_url(str(settings.database_url)), folder, {login: login.value for login in DatabaseLogin}
            )
        )
    except SetupFailedError as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED
    except (SQLAlchemyError, OSError) as error:  # only its kind: the text can hold a statement
        print(f"Not finished ({type(error).__name__}). Run the command again.", file=sys.stderr)
        return EXIT_FAILED
    print(DONE.format(folder=folder))
    if "database_url" in settings.model_fields_set:
        print(OWN_URL)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

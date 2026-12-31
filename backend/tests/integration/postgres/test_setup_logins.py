"""The set-up command on the real server, with throwaway names: the real logins belong to the whole server."""

from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from uuid import uuid4

import pytest
from shop_control.locking import exclusive_lock
from sqlalchemy import make_url, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin, read_password
from scripts.private_folder import ensure_private_folder
from scripts.setup_database_logins import SetupFailedError, set_up, write_secret
from tests.integration.postgres.conftest import run_as_admin

pytestmark = pytest.mark.integration
Names = Mapping[DatabaseLogin, str]
FIRST = "copilot"  # what a new database has


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A folder that does not exist yet: the command closes only what it makes itself."""
    return tmp_path / "database-logins"


@pytest.fixture
async def server() -> AsyncIterator[tuple[URL, Names]]:
    """An owner of its own on the real server, and the names of its logins."""
    suffix = uuid4().hex[:8]
    owner, names = f"setup_owner_{suffix}", {login: f"setup_{login}_{suffix}" for login in DatabaseLogin}
    await run_as_admin(f"CREATE ROLE {owner} SUPERUSER LOGIN PASSWORD '{FIRST}'")
    # One login exists already, as after a migration, and somebody gave it too much.
    await run_as_admin(f"CREATE ROLE {names[DatabaseLogin.API]} NOLOGIN CREATEDB CREATEROLE")
    address = make_url(str(get_settings().database_url))
    yield address.set(username=owner, password=FIRST, database="postgres"), names
    for role in (*names.values(), owner):
        await run_as_admin(f"DROP ROLE IF EXISTS {role}")


def contents(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


async def ask(url: URL, query: str = "SELECT session_user") -> object:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(query))).scalar_one()
    finally:
        await engine.dispose()


async def can_enter(url: URL, name: str, password: str | None) -> bool:
    try:
        return await ask(url.set(username=name, password=password)) == name
    except OperationalError:
        return False


async def test_every_login_gets_its_own_password(server: tuple[URL, Names], tmp_path: Path) -> None:
    url, names = server
    owner = url.username or ""

    await set_up(url, tmp_path, names)

    passwords = {name: read_password(tmp_path, name) for name in (*names.values(), owner)}
    assert len(set(passwords.values())) == 5
    assert all([await can_enter(url, name, password) for name, password in passwords.items()])
    assert not await can_enter(url, owner, FIRST)
    assert not await can_enter(url, names[DatabaseLogin.API], passwords[names[DatabaseLogin.WORKER]])
    powers = (
        "SELECT count(*) FROM pg_roles WHERE rolname = ANY(string_to_array('{names}', ',')) "
        "AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)"
    )
    entered = url.set(password=passwords[owner])
    assert await ask(entered, powers.format(names=",".join(names.values()))) == 0


async def test_running_it_again_keeps_the_passwords(server: tuple[URL, Names], tmp_path: Path) -> None:
    url, names = server
    await set_up(url, tmp_path, names)
    files = contents(tmp_path)
    api = names[DatabaseLogin.API]
    await run_as_admin(f"ALTER ROLE {api} NOLOGIN PASSWORD NULL")

    # With the first password in the URL, as from an old .env, and with one that never was right.
    await set_up(url, tmp_path, names)
    await set_up(url.set(password=uuid4().hex), tmp_path, names)

    assert contents(tmp_path) == files
    assert await can_enter(url, api, read_password(tmp_path, api))


async def test_an_interrupted_set_up_is_finished_by_the_next(
    server: tuple[URL, Names], tmp_path: Path
) -> None:
    url, names = server
    owner = url.username or ""
    kept = uuid4().hex
    # The files were written, and then the database went away.
    ensure_private_folder(tmp_path)
    write_secret(tmp_path / f"{owner}.password", f"{kept}\n")

    await set_up(url.set(password=kept), tmp_path, names)  # as the settings read it

    assert await can_enter(url, owner, kept)


async def test_without_a_known_password_nothing_changes(server: tuple[URL, Names], tmp_path: Path) -> None:
    url, names = server
    lost = uuid4().hex
    await run_as_admin(f"ALTER ROLE {url.username} PASSWORD '{lost}'")

    with pytest.raises(SetupFailedError, match="takes no known password") as caught:
        await set_up(url, tmp_path, names)

    assert list(contents(tmp_path)) == ["setup.lock"]
    assert lost not in str(caught.value)


async def test_whatever_was_given_by_hand_is_taken_away(server: tuple[URL, Names], tmp_path: Path) -> None:
    url, names = server
    api, worker, mcp = (
        names[login] for login in (DatabaseLogin.API, DatabaseLogin.WORKER, DatabaseLogin.MCP)
    )
    for name in (worker, mcp):
        await run_as_admin(f"CREATE ROLE {name}")
    for statement in (
        f"GRANT pg_read_all_data TO {api}",
        f"GRANT {worker} TO {api}",
        f"GRANT {api} TO {mcp} WITH ADMIN OPTION",
        f"ALTER ROLE {api} SET search_path = evil",
        f"ALTER ROLE {api} IN DATABASE postgres SET row_security = off",
    ):
        await run_as_admin(statement)

    await set_up(url, tmp_path, names)

    owner = url.set(password=read_password(tmp_path, url.username or ""))
    listed = ", ".join(f"'{name}'" for name in names.values())
    memberships = (
        "SELECT count(*) FROM pg_auth_members "  # noqa: S608  names of this test
        f"WHERE member::regrole::name IN ({listed}) OR roleid::regrole::name IN ({listed})"
    )
    assert await ask(owner, memberships) == 0
    settings = (
        "SELECT json_object_agg(rolname, setconfig) FROM pg_db_role_setting "  # noqa: S608  as above
        f"JOIN pg_roles ON pg_roles.oid = setrole WHERE rolname IN ({listed})"
    )
    timeouts = ["lock_timeout=10s", "idle_in_transaction_session_timeout=30s"]
    waiting = {name: timeouts for name in names.values() if name != mcp}
    assert await ask(owner, settings) == waiting
    limits = f"SELECT array_agg(DISTINCT rolconnlimit) FROM pg_roles WHERE rolname IN ({listed})"  # noqa: S608
    assert await ask(owner, limits) == [25]


async def test_a_second_set_up_at_the_same_time_is_refused(server: tuple[URL, Names], tmp_path: Path) -> None:
    url, names = server
    folder = tmp_path
    ensure_private_folder(folder)
    write_secret(folder / "setup.lock", "")

    with exclusive_lock(folder / "setup.lock"), pytest.raises(SetupFailedError, match="Another set-up"):
        await set_up(url, folder, names)

    assert list(contents(folder)) == ["setup.lock"]
    await set_up(url, folder, names)

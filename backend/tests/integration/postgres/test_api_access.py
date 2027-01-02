"""Who gets in: tokens, roles, host and origin names, and the database login of the api."""

from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from uuid import uuid4

import jwt
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from copilot.core.config import Settings, get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import create_database, transaction
from copilot.core.errors import WrongDatabaseLoginError
from copilot.features.access import ApiRole
from copilot.features.access.constants import MAX_FAILED_LOGINS
from copilot.features.access.models import ApiTokenRow
from copilot.features.access.service import revoke_token, token_sha256
from copilot.main import create_app
from scripts.api_token import parse, run
from tests.integration.postgres.api_rows import add_incident
from tests.integration.postgres.api_server import Api, add_token, running_api
from tests.integration.postgres.logins import database_as

pytestmark = pytest.mark.integration
# As the tool server's tokens look: a signed JWT.
TOOL_TOKEN = jwt.encode({"sub": "agent"}, "made-up-signing-key-of-32-bytes!", algorithm="HS256")
DECIDE = {"approved": True, "sha256": "0" * 64}


@pytest.fixture
async def api(migrated_database: str) -> AsyncIterator[Api]:
    async with running_api() as api:
        yield api


async def status_of(api: Api, token: str | None, **headers: str) -> int:
    async with api.client(token, headers=headers) as client:
        return (await client.get("/incidents")).status_code


async def test_only_a_valid_token_of_the_api_opens_it(api: Api) -> None:
    expired = await add_token(api.owner, "old", ApiRole.RESPONDER, timedelta(milliseconds=200))
    revoked = await add_token(api.owner, "gone", ApiRole.RESPONDER)
    async with transaction(api.owner.sessions) as session:
        await revoke_token(session, "gone")
        await session.execute(text("SELECT pg_sleep(0.3)"))

    async with api.client() as client:
        bare = await client.get("/incidents")
        cookie = await client.get("/incidents", headers={"Cookie": f"token={api.responder}"})
        in_url = await client.get("/incidents", params={"token": api.responder})

    assert (bare.status_code, bare.headers["www-authenticate"]) == (401, "Bearer")
    assert (bare.json()["code"], cookie.status_code, in_url.status_code) == ("access.unauthorized", 401, 401)
    for token in (TOOL_TOKEN, "copilot_api_" + "x" * 43, expired, revoked):
        assert await status_of(api, token) == HTTPStatus.UNAUTHORIZED
    assert await status_of(api, api.viewer) == HTTPStatus.OK


@pytest.mark.parametrize(
    "path", [f"/actions/{uuid4()}/decision", f"/incidents/{uuid4()}/runs", f"/runs/{uuid4()}/cancel"]
)
async def test_a_viewer_changes_nothing(api: Api, path: str) -> None:
    async with api.client(api.viewer) as client:
        response = await client.post(path, json=DECIDE)
    async with api.client(TOOL_TOKEN) as client:
        tool = await client.post(path, json=DECIDE)

    assert (response.status_code, response.json()["code"]) == (403, "access.forbidden_role")
    assert tool.status_code == HTTPStatus.UNAUTHORIZED


async def test_only_its_own_host_and_origin_names_are_answered(api: Api) -> None:
    port = api.url.rsplit(":", 1)[1]

    assert await status_of(api, api.viewer, Host=f"localhost:{port}") == 200
    assert await status_of(api, api.viewer, Origin=f"http://127.0.0.1:{port}") == 200
    for headers in ({"Host": "evil.example"}, {"Host": "127.0.0.1"}, {"Host": f"127.0.0.1.evil:{port}"}):
        assert await status_of(api, api.viewer, **headers) == 403
    for origin in ("http://evil.example", "null", f"https://127.0.0.1:{port}"):
        assert await status_of(api, api.viewer, Origin=origin) == 403


async def test_no_answer_allows_another_origin(api: Api) -> None:
    async with api.client() as client:
        response = await client.options(
            "/incidents", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"}
        )

    assert response.status_code == HTTPStatus.FORBIDDEN
    assert not [name for name in response.headers if name.startswith("access-control-")]


async def test_failed_logins_are_capped_and_a_valid_token_still_works(api: Api) -> None:
    statuses = [await status_of(api, "wrong") for _ in range(MAX_FAILED_LOGINS + 2)]

    assert statuses == [401] * MAX_FAILED_LOGINS + [429] * 2
    assert await status_of(api, api.responder) == HTTPStatus.OK


async def test_no_token_reaches_a_log_line(
    migrated_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async with running_api() as api:
        incident_id = await add_incident(api.owner)
        async with api.client(api.responder) as client:
            await client.post(f"/incidents/{incident_id}/runs")
            await client.get("/incidents", params={"access_token": api.viewer})
        await status_of(api, api.viewer + "x")
        await status_of(api, api.viewer, Host="evil.example")

    logged = "".join(capsys.readouterr())
    assert "login_refused" in logged
    assert api.viewer not in logged
    assert api.responder not in logged


async def test_only_the_api_reads_tokens_and_nobody_but_the_owner_writes_them(migrated_database: str) -> None:
    writes = text("UPDATE api_tokens SET revoked_at = NULL")
    for login in (DatabaseLogin.API, DatabaseLogin.WORKER, DatabaseLogin.EXECUTOR, DatabaseLogin.MCP):
        async with database_as(login) as database:
            if login is not DatabaseLogin.API:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    async with transaction(database.sessions) as session:
                        await session.execute(select(ApiTokenRow))
            with pytest.raises(ProgrammingError, match="permission denied"):
                async with transaction(database.sessions) as session:
                    await session.execute(writes)


async def test_the_command_stores_the_hash_and_prints_the_token_once(
    migrated_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    create = parse(["create", "--name", "laptop", "--role", "responder", "--days", "2"])

    assert await run(create) == 0
    token = capsys.readouterr().out.split()[0]
    assert await run(create) == 1  # the name is taken
    assert await run(parse(["list"])) == 0
    listed = capsys.readouterr().out
    assert await run(parse(["revoke", "--name", "laptop"])) == 0
    assert await run(parse(["revoke", "--name", "laptop"])) == 1

    assert token.startswith("copilot_api_")
    assert "laptop  responder" in listed
    assert token not in listed
    database = create_database(get_settings())
    async with transaction(database.sessions) as session:
        rows = (await session.scalars(select(ApiTokenRow))).all()
    await database.close()
    assert [(row.sha256, row.revoked_at is not None) for row in rows] == [(token_sha256(token), True)]


async def test_the_api_does_not_start_as_the_owner(migrated_database: str) -> None:
    app = create_app(Settings())
    with pytest.raises(WrongDatabaseLoginError):
        async with app.router.lifespan_context(app):
            pass

    allowed = create_app(Settings(dev_allow_database_owner=True))
    async with allowed.router.lifespan_context(allowed):
        pass

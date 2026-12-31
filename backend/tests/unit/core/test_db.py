"""What a caller sees when there is no database at all."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from copilot.core.config import get_settings
from copilot.core.database_logins import database_url
from copilot.core.db import create_database, transaction
from copilot.core.errors import DatabaseLostError


async def closed_port() -> int:
    """A port that was free a moment ago."""
    server = await asyncio.start_server(lambda *_: None, "127.0.0.1", 0)
    port: int = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    return port


async def test_a_closed_port_is_a_lost_database(capsys: pytest.CaptureFixture[str]) -> None:
    hidden = uuid4().hex
    url = database_url("user", hidden, f"127.0.0.1:{await closed_port()}")
    database = create_database(get_settings().model_copy(update={"database_url": url}), timeout_s=5)

    with pytest.raises(DatabaseLostError) as caught:
        async with transaction(database.sessions) as session:
            await session.execute(text("SELECT 1"))

    assert caught.value.__cause__ is None
    assert hidden not in capsys.readouterr().out
    await database.close()

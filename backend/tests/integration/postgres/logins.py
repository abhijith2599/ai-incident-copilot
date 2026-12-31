"""A database as the login of one process sees it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event

from copilot.core.config import Settings, get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database


@asynccontextmanager
async def database_as(
    login: DatabaseLogin, settings: Settings | None = None, timeout_s: float = 30.0
) -> AsyncIterator[Database]:
    """The migrated test database with the rights of `login`.

    The owner takes over its identity, which gives exactly its rights. Entering with a password would need
    one, and logins belong to the whole server: a test would change the real ones of this laptop.
    """
    database = create_database(settings or get_settings(), timeout_s=timeout_s)

    # Any: the driver's connection, wrapped by SQLAlchemy.
    @event.listens_for(database.engine.sync_engine, "connect")
    def become(connection: Any, _: Any) -> None:
        cursor = connection.cursor()
        cursor.execute(f"SET SESSION AUTHORIZATION {login}")
        cursor.close()
        connection.commit()

    try:
        yield database
    finally:
        await database.close()

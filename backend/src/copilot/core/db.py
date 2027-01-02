"""Async database engine, session factory and the declarative base of every ORM model.

Nothing connects or reads settings at import time: the process that needs a database creates one and
closes it on shutdown.
"""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from pydantic import PostgresDsn
from sqlalchemy import MetaData, text
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from copilot.core.constants import DEFAULT_DB_TIMEOUT_SECONDS
from copilot.core.database_logins import OWNER, DatabaseLogin
from copilot.core.errors import DatabaseLostError, WrongDatabaseLoginError
from copilot.core.logging import get_logger

# Fixed names, so a migration can name the constraint it changes and drift checks can compare them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
log = get_logger(__name__)


class Base(DeclarativeBase):
    """Base of all ORM models; Alembic compares the migrations against its metadata."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def one_of(column: str, values: Iterable[str]) -> str:
    """The SQL of a check that `column` holds one of these fixed values. Only for constants of the code."""
    return f"{column} IN ({', '.join(f"'{value}'" for value in values)})"


@dataclass(frozen=True, slots=True)
class Database:
    """One connection pool and the sessions drawn from it."""

    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

    async def close(self) -> None:
        """Close every pooled connection."""
        await self.engine.dispose()


class DatabaseSettings(Protocol):
    """What `create_database` needs of the settings of a process."""

    @property
    def database_url(self) -> PostgresDsn:
        """The database and the login."""
        ...


def create_database(settings: DatabaseSettings, *, timeout_s: float = DEFAULT_DB_TIMEOUT_SECONDS) -> Database:
    """Create the pool for `settings.database_url` without connecting yet.

    Args:
        settings: Where the database URL comes from.
        timeout_s: Upper bound for connecting, waiting for a pooled connection and each statement.
    """
    # hide_parameters keeps bound values out of the error text; the DETAIL that Postgres itself adds is
    # removed by the log pipeline.
    engine = create_async_engine(
        str(settings.database_url),
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=timeout_s,
        connect_args={"timeout": timeout_s, "command_timeout": timeout_s},
    )
    return Database(engine=engine, sessions=async_sessionmaker(engine, expire_on_commit=False))


@asynccontextmanager
async def transaction(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """One transaction, committed when the block ends.

    Raises:
        DatabaseLostError: The database failed. A mistake of ours, such as a broken rule of a table, keeps its
            own error.
    """
    try:
        async with sessions.begin() as session:
            yield session
    except (DataError, IntegrityError, ProgrammingError):
        raise
    except (SQLAlchemyError, OSError, TimeoutError) as error:
        # A closed port and a time limit come as Python's own errors, which SQLAlchemy does not wrap.
        # Only the type: driver messages carry the address and the values.
        log.warning("database_lost", error=type(error).__name__)
        raise DatabaseLostError from None


async def require_login(database: Database, login: DatabaseLogin, *, allow_owner: bool = False) -> None:
    """Refuse to go on unless the database knows this process as `login`.

    Api, worker and executor call it once at their start, before any other work.

    Args:
        database: The one the process will use.
        login: The login of this process.
        allow_owner: `settings.dev_allow_database_owner`; the owner is then accepted with a warning.

    Raises:
        WrongDatabaseLoginError: It is another login.
        DatabaseLostError: The database does not answer.
    """
    async with transaction(database.sessions) as session:
        found = await session.scalar(text("SELECT session_user"))
    if found == login:
        return
    if found == OWNER and allow_owner:
        log.warning("database_owner_allowed", login=login.value)
        return
    log.error("wrong_database_login", login=login.value, found=found)
    raise WrongDatabaseLoginError

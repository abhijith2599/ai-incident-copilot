"""Async database engine, session factory and the declarative base of every ORM model.

Nothing connects or reads settings at import time: the process that needs a database creates one and
closes it on shutdown.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from copilot.core.config import Settings

# Fixed names, so a migration can name the constraint it changes and drift checks can compare them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base of all ORM models; Alembic compares the migrations against its metadata."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


@dataclass(frozen=True, slots=True)
class Database:
    """One connection pool and the sessions drawn from it."""

    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

    async def close(self) -> None:
        """Close every pooled connection."""
        await self.engine.dispose()


def create_database(settings: Settings, *, timeout_s: float | None = None) -> Database:
    """Create the pool for `settings.database_url` without connecting yet.

    Args:
        settings: Where the database URL comes from.
        timeout_s: Upper bound for connecting, waiting for a pooled connection and each statement.
            None keeps the driver and pool defaults.
    """
    options: dict[str, Any] = {}  # Any: keyword arguments of differing types for SQLAlchemy
    if timeout_s is not None:
        options = {
            "pool_timeout": timeout_s,
            "connect_args": {"timeout": timeout_s, "command_timeout": timeout_s},
        }
    # hide_parameters: a driver error must not carry the stored values into a log.
    engine = create_async_engine(
        str(settings.database_url), pool_pre_ping=True, hide_parameters=True, **options
    )
    return Database(engine=engine, sessions=async_sessionmaker(engine, expire_on_commit=False))

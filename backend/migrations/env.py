"""Alembic environment: async engine, URL from `Settings.database_url`.

LangGraph checkpoint tables are created by its own `setup()` and stay outside these migrations.
"""

import asyncio
from typing import Any

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from copilot.core.config import get_settings
from copilot.core.db import Base
from copilot.engine.actions import models as action_models  # noqa: F401  registers the tables
from copilot.engine.agent.store import models as run_models  # noqa: F401  registers the tables
from copilot.engine.incidents import models as incident_models  # noqa: F401  registers the tables
from copilot.engine.llm_gateway import models as quota_models  # noqa: F401  registers the table
from copilot.engine.mcp_server.audit import models as audit_models  # noqa: F401  registers the table
from copilot.engine.recorder import models as recorder_models  # noqa: F401  registers the table
from copilot.features.access import models as access_models  # noqa: F401  registers the table

target_metadata = Base.metadata


# Any: Alembic passes schema objects of several unrelated types.
def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    """Leave tables the models don't know (LangGraph's checkpoints) out of autogenerate."""
    return not (type_ == "table" and reflected and compare_to is None)


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of connecting."""
    context.configure(
        url=str(get_settings().database_url), target_metadata=target_metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Connect with the async engine and run the migrations."""
    engine = create_async_engine(str(get_settings().database_url))
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

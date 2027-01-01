"""A throwaway database on the local Postgres (compose `core`, or the CI service) for each test."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from copilot.core.config import get_settings
from copilot.worker import confirm, ending, lease, service
from tests.integration.postgres.worker_parts import Shop
from tests.integration.postgres.workflow_parts import Workflow

BACKEND_ROOT = Path(__file__).resolve().parents[3]


def alembic_config() -> Config:
    config = Config(BACKEND_ROOT / "alembic.ini")
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    return config


async def migrate(revision: str, *, down: bool = False) -> None:
    config = alembic_config()
    # A thread: migrations/env.py starts its own event loop.
    await asyncio.to_thread(command.downgrade if down else command.upgrade, config, revision)


async def run_as_admin(statement: str) -> None:
    server = make_url(str(get_settings().database_url)).set(database="postgres")
    engine = create_async_engine(server, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def template_database() -> Iterator[str]:
    """A migrated database to copy, which takes a second where the migrations take many."""
    name = f"template_test_{uuid4().hex[:12]}"
    server = make_url(str(get_settings().database_url))
    asyncio.run(run_as_admin(f"CREATE DATABASE {name}"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", server.set(database=name).render_as_string(hide_password=False))
        get_settings.cache_clear()
        command.upgrade(alembic_config(), "head")
    get_settings.cache_clear()
    yield name
    asyncio.run(run_as_admin(f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture
async def copied_database(template_database: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """A migrated database of its own, but without the rights that belong to a database as a whole."""
    name = f"copy_test_{uuid4().hex[:12]}"
    url = make_url(str(get_settings().database_url)).set(database=name)
    await run_as_admin(f"CREATE DATABASE {name} TEMPLATE {template_database}")
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    get_settings.cache_clear()
    try:
        yield url.render_as_string(hide_password=False)
    finally:
        monkeypatch.delenv("DATABASE_URL")
        get_settings.cache_clear()
        await run_as_admin(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
async def empty_database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    name = f"audit_test_{uuid4().hex[:12]}"
    server = make_url(str(get_settings().database_url))
    await run_as_admin(f"CREATE DATABASE {name}")
    url = server.set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    try:
        yield url
    finally:
        monkeypatch.delenv("DATABASE_URL")
        get_settings.cache_clear()
        await run_as_admin(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
async def migrated_database(empty_database: str) -> str:
    await migrate("head")
    return empty_database


@pytest.fixture
async def workflow(copied_database: str) -> AsyncIterator[Workflow]:
    workflow = Workflow()
    yield workflow
    await workflow.close()


@pytest.fixture
async def shop(workflow: Workflow, monkeypatch: pytest.MonkeyPatch) -> Shop:
    """A worker that does not wait long."""
    for module, name in (
        (confirm, "LOOK_AGAIN_S"),
        (confirm, "PROMETHEUS_AGAIN_S"),
        (ending, "STORE_AGAIN_S"),
        (lease, "RENEW_AGAIN_S"),
        (lease, "RENEW_EVERY_S"),
        (service, "POLL_EVERY_S"),
        (service, "LOOK_EVERY_S"),
    ):
        monkeypatch.setattr(module, name, 0.05)
    return await Shop.open(workflow)

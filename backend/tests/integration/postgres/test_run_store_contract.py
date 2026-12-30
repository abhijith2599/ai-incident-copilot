from collections.abc import AsyncIterator
from functools import partial

import pytest

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.agent.store import PostgresRunStore
from tests.integration.postgres.run_rows import read_run
from tests.unit.engine.agent.run_store_contract import Harness, RunStoreContract

pytestmark = pytest.mark.integration


@pytest.fixture
async def harness(migrated_database: str) -> AsyncIterator[Harness]:
    database = create_database(get_settings())
    yield Harness(PostgresRunStore(database.sessions), partial(read_run, database))
    await database.close()


class TestPostgresRunStore(RunStoreContract):
    pass

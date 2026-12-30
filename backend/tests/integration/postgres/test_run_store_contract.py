from collections.abc import AsyncIterator
from functools import partial

import pytest
from sqlalchemy.exc import IntegrityError

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.llm_gateway.contracts import Route
from tests.integration.postgres.run_rows import read_run
from tests.unit.engine.agent.parts import run_request
from tests.unit.engine.agent.run_store_contract import Harness, RunStoreContract

pytestmark = pytest.mark.integration


@pytest.fixture
async def harness(migrated_database: str) -> AsyncIterator[Harness]:
    database = create_database(get_settings())
    yield Harness(PostgresRunStore(database.sessions), partial(read_run, database))
    await database.close()


class TestPostgresRunStore(RunStoreContract):
    async def test_another_broken_rule_is_not_reported_as_a_used_id(self, harness: Harness) -> None:
        no_models = Route.model_construct(tier="strong", models=(), pinned=False)

        with pytest.raises(IntegrityError, match="ck_runs_models"):
            await harness.store.start(run_request(), no_models)

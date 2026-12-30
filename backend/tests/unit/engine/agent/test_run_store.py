from uuid import UUID

import pytest

from copilot.engine.agent.store import InMemoryRunStore, StoredRun
from tests.unit.engine.agent.run_store_contract import Harness, RunStoreContract


@pytest.fixture
def harness() -> Harness:
    store = InMemoryRunStore()

    async def stored(run_id: UUID) -> StoredRun:
        return store.get(run_id)

    return Harness(store, stored)


class TestInMemoryRunStore(RunStoreContract):
    pass

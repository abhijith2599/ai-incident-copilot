from collections.abc import AsyncIterator

import pytest
from sqlalchemy import update

from copilot.core.config import get_settings
from copilot.core.db import Database, create_database
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.recorder import PostgresRecordingStore
from copilot.engine.recorder.errors import StaleRecordingError
from copilot.engine.recorder.models import LlmCall
from tests.unit.engine.recorder.store_contract import Harness, RecordingStoreContract, recorded

pytestmark = pytest.mark.integration


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


@pytest.fixture
def harness(database: Database) -> Harness:
    return Harness(PostgresRecordingStore(database.sessions), PostgresRunStore(database.sessions))


class TestPostgresRecordingStore(RecordingStoreContract):
    async def test_a_changed_row_is_not_loaded(self, harness: Harness, database: Database) -> None:
        run_id = await harness.new_run()
        call = recorded(run_id)
        await harness.recordings.save(call)
        changed = call.response.model_dump(mode="json") | {"text": "sk-not-to-be-shown"}
        async with database.sessions.begin() as session:
            await session.execute(update(LlmCall).values(response=changed))

        with pytest.raises(StaleRecordingError, match="not the one that was recorded") as error:
            await harness.recordings.load(run_id)

        assert "sk-not-to-be-shown" not in str(error.value)
        assert error.value.__suppress_context__

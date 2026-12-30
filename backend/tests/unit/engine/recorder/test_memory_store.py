import pytest

from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.recorder import InMemoryRecordingStore
from tests.unit.engine.recorder.store_contract import Harness, RecordingStoreContract, recorded


@pytest.fixture
def harness() -> Harness:
    runs = InMemoryRunStore()
    return Harness(InMemoryRecordingStore(runs.has), runs)


class TestInMemoryRecordingStore(RecordingStoreContract):
    async def test_changing_what_was_loaded_changes_nothing_stored(self, harness: Harness) -> None:
        run_id = await harness.new_run()
        await harness.recordings.save(recorded(run_id))

        [loaded] = await harness.recordings.load(run_id)
        loaded.request.json_schema["type"] = "array"

        assert list(await harness.recordings.load(run_id)) == [recorded(run_id)]

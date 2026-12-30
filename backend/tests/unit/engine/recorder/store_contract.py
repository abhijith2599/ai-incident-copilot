"""Behaviour every recording store must have. Each implementation subclasses it and provides `harness`."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from copilot.engine.agent.contracts import RunStore
from copilot.engine.llm_gateway.contracts import CallKey, ModelSettings
from copilot.engine.recorder.contracts import RecordedCall, RecordingStore
from tests.unit.engine.agent.parts import ROUTE, run_request
from tests.unit.engine.llm_gateway.requests import chat_request, chat_response
from tests.unit.engine.recorder.registry import registry

SETTINGS: ModelSettings = registry().model("model-a").settings
HOSTILE = "a\x00b\ud800 \u202e" + "[" * 5_000


@dataclass
class Harness:
    recordings: RecordingStore
    runs: RunStore

    async def new_run(self) -> UUID:
        request = run_request()
        await self.runs.start(request, ROUTE)
        return request.run_id


def recorded(run_id: UUID, seq: int = 1, text: str = "{}") -> RecordedCall:
    key = CallKey(run_id=run_id, node="diagnose", seq=seq)
    return RecordedCall.of(key, chat_request(), chat_response(text=text), SETTINGS)


class RecordingStoreContract:
    async def test_calls_come_back_in_the_order_of_their_numbers(self, harness: Harness) -> None:
        run_id = await harness.new_run()
        for seq in (3, 1, 2):
            await harness.recordings.save(recorded(run_id, seq))

        loaded = await harness.recordings.load(run_id)

        assert list(loaded) == [recorded(run_id, seq) for seq in (1, 2, 3)]

    async def test_a_run_without_calls_has_none(self, harness: Harness) -> None:
        assert list(await harness.recordings.load(await harness.new_run())) == []

    async def test_a_hostile_answer_comes_back_unchanged(self, harness: Harness) -> None:
        run_id = await harness.new_run()
        await harness.recordings.save(recorded(run_id, text=HOSTILE))

        [loaded] = await harness.recordings.load(run_id)

        assert loaded == recorded(run_id, text=HOSTILE)

    async def test_the_order_of_a_schema_is_kept(self, harness: Harness) -> None:
        run_id = await harness.new_run()
        request = chat_request(json_schema={"type": "object", "properties": {"z": {}, "a": {}}})
        key = CallKey(run_id=run_id, node="diagnose", seq=1)
        await harness.recordings.save(RecordedCall.of(key, request, chat_response(), SETTINGS))

        [loaded] = await harness.recordings.load(run_id)

        assert list(loaded.request.json_schema["properties"]) == ["z", "a"]

    async def test_a_number_is_answered_once(self, harness: Harness) -> None:
        run_id = await harness.new_run()
        await harness.recordings.save(recorded(run_id))

        with pytest.raises(ValueError, match="cannot be stored") as error:
            await harness.recordings.save(recorded(run_id, text="sk-not-to-be-shown"))

        assert "sk-not-to-be-shown" not in repr(error.value)
        assert error.value.__context__ is None or error.value.__suppress_context__
        assert list(await harness.recordings.load(run_id)) == [recorded(run_id)]

    async def test_a_call_needs_its_run(self, harness: Harness) -> None:
        with pytest.raises(ValueError, match="cannot be stored"):
            await harness.recordings.save(recorded(uuid4()))

    async def test_parallel_runs_keep_their_own_calls(self, harness: Harness) -> None:
        runs = [await harness.new_run(), await harness.new_run()]
        calls = [recorded(run_id, seq, text=str(run_id)) for seq in range(1, 11) for run_id in runs]

        await asyncio.gather(*(harness.recordings.save(call) for call in calls))

        for run_id in runs:
            loaded = await harness.recordings.load(run_id)
            assert [call.key.seq for call in loaded] == list(range(1, 11))
            assert {call.response.text for call in loaded} == {str(run_id)}

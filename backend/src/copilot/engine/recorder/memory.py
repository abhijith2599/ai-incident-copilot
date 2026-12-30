"""Recorded calls in memory, for tests. It refuses whatever the database would refuse."""

from collections.abc import Callable, Sequence
from uuid import UUID

from copilot.engine.recorder.contracts import RecordedCall
from copilot.engine.recorder.messages import RecorderMessages


class InMemoryRecordingStore:
    """A `RecordingStore`."""

    def __init__(self, has_run: Callable[[UUID], bool]) -> None:
        """`has_run` says whether a run was started, which the database checks with a foreign key."""
        self._has_run = has_run
        self._calls: dict[tuple[UUID, int], RecordedCall] = {}

    async def save(self, call: RecordedCall) -> None:
        """See `RecordingStore.save`."""
        place = (call.key.run_id, call.key.seq)
        if place in self._calls or not self._has_run(call.key.run_id):
            raise ValueError(RecorderMessages.NOT_STORABLE)
        self._calls[place] = call.model_copy(deep=True)

    async def load(self, run_id: UUID) -> Sequence[RecordedCall]:
        """See `RecordingStore.load`."""
        places = sorted(place for place in self._calls if place[0] == run_id)
        return [self._calls[place].model_copy(deep=True) for place in places]

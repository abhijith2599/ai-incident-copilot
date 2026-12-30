"""Recorded calls in Postgres, one row of `llm_calls` each."""

from collections.abc import Sequence
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.core.db import transaction
from copilot.engine.recorder.contracts import RecordedCall
from copilot.engine.recorder.errors import invalid_recording
from copilot.engine.recorder.messages import RecorderMessages
from copilot.engine.recorder.models import LlmCall


class PostgresRecordingStore:
    """A `RecordingStore`.

    Use it next to the agent's run store: `llm_calls` refers to its table, see `recorder.models`.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Use `sessions` for every read and write."""
        self._sessions = sessions

    async def save(self, call: RecordedCall) -> None:
        """See `RecordingStore.save`."""
        statement = insert(LlmCall).values(
            run_id=call.key.run_id,
            seq=call.key.seq,
            node=call.key.node,
            request=call.request.model_dump(mode="json"),
            request_sha256=call.request_sha256,
            response=call.response.model_dump(mode="json"),
            response_sha256=call.response_sha256,
            model_settings=call.model_settings.model_dump(mode="json"),
        )
        try:
            async with transaction(self._sessions) as session:
                await session.execute(statement)
        except IntegrityError:
            # `from None`: the database's text quotes the row, with the whole prompt and answer.
            raise ValueError(RecorderMessages.NOT_STORABLE) from None

    async def load(self, run_id: UUID) -> Sequence[RecordedCall]:
        """See `RecordingStore.load`."""
        statement = select(LlmCall).where(LlmCall.run_id == run_id).order_by(LlmCall.seq)
        async with transaction(self._sessions) as session:
            rows = (await session.scalars(statement)).all()
        try:
            return [_call(row) for row in rows]
        except ValidationError as error:
            raise invalid_recording(error) from None


def _call(row: LlmCall) -> RecordedCall:
    return RecordedCall.model_validate(
        {
            "key": {"run_id": row.run_id, "node": row.node, "seq": row.seq},
            "request": row.request,
            "request_sha256": row.request_sha256,
            "response": row.response,
            "response_sha256": row.response_sha256,
            "model_settings": row.model_settings,
        }
    )

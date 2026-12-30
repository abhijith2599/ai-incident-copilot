"""Contracts of the flight recorder: every model answer, kept so that a run can be repeated offline."""

from collections.abc import Sequence
from typing import Final, Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from copilot.engine.llm_gateway.contracts import (
    CallKey,
    ChatClient,
    ChatRequest,
    ChatResponse,
    ModelSettings,
    Sha256,
)

RECORDING_VERSION: Final = 1


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RecordedCall(_Frozen):
    """One answered call. Building one checks both hashes, so a changed entry cannot be loaded.

    It holds only these fields: never a header, a key or the body of an error.
    """

    key: CallKey
    request: ChatRequest
    request_sha256: Sha256
    response: ChatResponse
    response_sha256: Sha256
    model_settings: ModelSettings  # of `response.model` in models.yaml when the answer was recorded

    @model_validator(mode="after")
    def _hashes_match(self) -> Self:
        if self.request_sha256 != self.request.sha256():
            raise ValueError("the request is not the one that was recorded")
        if self.response_sha256 != self.response.sha256():
            raise ValueError("the answer is not the one that was recorded")
        return self

    @classmethod
    def of(
        cls, key: CallKey, request: ChatRequest, response: ChatResponse, model_settings: ModelSettings
    ) -> Self:
        """Record an answer."""
        return cls(
            key=key,
            request=request,
            request_sha256=request.sha256(),
            response=response,
            response_sha256=response.sha256(),
            model_settings=model_settings,
        )


class Recording(_Frozen):
    """The file that a replay starts from. `run` and `report` are opaque here: the agent defines them.

    `run` is the agent's `RunRequest` and `report` its `RunReport`, both as JSON.
    """

    version: Literal[1] = RECORDING_VERSION
    run: dict[str, JsonValue]
    report: dict[str, JsonValue]
    calls: tuple[RecordedCall, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _calls_are_of_one_run(self) -> Self:
        numbers = {call.key.seq for call in self.calls}
        if len(numbers) != len(self.calls) or len({call.key.run_id for call in self.calls}) != 1:
            raise ValueError("a recording holds every call once, all of one run")
        return self


class RecordingStore(Protocol):
    """Where answers are kept. Implemented in memory and on `llm_calls` in `recorder`."""

    async def save(self, call: RecordedCall) -> None:
        """Keep the call, committed on return. The run must have been started in the `RunStore`.

        Raises:
            ValueError: The run has an answer with this `seq`. A second one would make a replay ambiguous.
        """
        ...

    async def load(self, run_id: UUID) -> Sequence[RecordedCall]:
        """All calls of the run, ordered by `seq`; empty when there are none.

        Raises:
            StaleRecordingError: A stored call no longer matches its hashes.
        """
        ...


class ReplayClient(ChatClient, Protocol):
    """Answers from one run's recording and never from a model. Implemented by `ReplayChat` in `recorder`.

    `ReplayChat(calls, registry)` matches node, call number and request hash, but not the run id, and
    raises `StaleRecordingError` when `registry` has other settings for a recorded model or
    another pinned one.

    Its counterpart `RecordingChat(inner, store, registry)` is a plain `ChatClient`: it saves every answer of
    `inner` before returning it, and lets errors pass unrecorded.
    """

    def check_all_used(self) -> None:
        """Raise `StaleRecordingError` when a recorded call was not asked for."""
        ...

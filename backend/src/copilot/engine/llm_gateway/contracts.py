"""Contracts of a model call.

A call passes these layers, each a `ChatClient` except the first:
`StructuredLlm` (parse, check, one repair), `RecordingChat` or `ReplayChat`, `RoutedChat` (limits, retries,
failover), HTTP. The recorder sits below the parser, so a replay runs the real parser on the raw text.
"""

import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, StringConstraints

from copilot.common.hashing import canonical_sha256
from copilot.engine.llm_gateway.registry import ModelQuota, ModelSettings, Route

FINISH_STOP: Final = "stop"
FINISH_LENGTH: Final = "length"  # the output limit was reached, so the text is cut
NODE_PATTERN: Final = r"^[a-z][a-z0-9_]{0,31}$"
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
Sha256 = Annotated[str, StringConstraints(pattern=SHA256_PATTERN)]

__all__ = [
    "FINISH_LENGTH",
    "FINISH_STOP",
    "NODE_PATTERN",
    "SHA256_PATTERN",
    "CallKey",
    "ChatClient",
    "ChatMessage",
    "ChatRequest",
    "ChatResponse",
    "Check",
    "DayExhausted",
    "ModelQuota",
    "ModelSettings",
    "QuotaStore",
    "Reservation",
    "RetryAt",
    "Route",
    "Sha256",
    "StructuredLlm",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CallKey(_Frozen):
    """Which call of a run this is. The graph chooses it, so a replay arrives at the same keys.

    `seq` counts the calls of the whole run, whatever the node, so it identifies a call within its run. A
    caller of `StructuredLlm.ask` leaves the next number free, because the repair takes it: the diagnosis
    uses 1 and 3, its repairs 2 and 4.
    """

    run_id: UUID
    node: str = Field(pattern=NODE_PATTERN)
    seq: PositiveInt

    def for_repair(self) -> "CallKey":
        """The key of the repair of this call."""
        return self.model_copy(update={"seq": self.seq + 1})


class ChatMessage(_Frozen):
    """One message of the conversation."""

    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(_Frozen):
    """What a model is asked. It holds no clock, run id, call id or path, or a replay could never match."""

    route: Route
    messages: tuple[ChatMessage, ...] = Field(min_length=1)
    schema_name: str = Field(pattern=NODE_PATTERN)
    # Any: a JSON schema, from `schemas.strict_json_schema`.
    json_schema: dict[str, Any]
    # An upper bound. `RoutedChat` lowers it to the limit of the model it chooses.
    max_output_tokens: PositiveInt
    temperature: float = Field(ge=0, le=2)

    def sha256(self) -> str:
        """The hash of the whole request. Any change of any field, also a new one, changes it.

        So does another order of the schema's fields, because a model fills them in that order.
        """
        content = self.model_dump(mode="json")
        content["json_schema"] = json.dumps(content["json_schema"])  # as text, which keeps the order
        return canonical_sha256(content)


class ChatResponse(_Frozen):
    """What came back, unparsed. `text` may be empty, cut off or hostile."""

    text: str
    model: str  # our alias of the model that was asked
    served_model: str  # what the provider says answered
    finish_reason: str  # as sent; compare with FINISH_LENGTH
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt  # reasoning included
    latency_ms: NonNegativeInt

    def sha256(self) -> str:
        """The canonical hash of the whole answer."""
        return canonical_sha256(self.model_dump(mode="json"))


class ChatClient(Protocol):
    """Sends one request.

    Implemented by `RoutedChat` in `llm_gateway` (the network) and by `RecordingChat` and `ReplayChat` in
    `recorder`. Safe to call from several tasks at once.
    """

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        """The raw answer. An empty or cut answer is returned, not raised, so that it gets recorded.

        Raises:
            LlmDeferredError: No model of the route answered within the cap on attempts and time.
            StaleRecordingError: Only from a replay, which has no answer to exactly this request.
        """
        ...


class Reservation(_Frozen):
    """Room for one attempt. It is counted from now on, whatever becomes of the attempt."""

    id: UUID
    tokens: PositiveInt


class RetryAt(_Frozen):
    """The minute limit is reached, or the provider asked to wait."""

    at: datetime
    # Measured on the database's clock, which can differ from ours: sleep this long, don't compute it.
    wait_s: float = Field(ge=0)


class DayExhausted(_Frozen):
    """The day limit is reached, or the provider said so."""

    until: datetime


class QuotaStore(Protocol):
    """Counts calls and tokens per account and model, in all processes that share the store.

    Implemented by `PostgresQuotaStore` in `llm_gateway`; every time is the database's. Every method raises
    `LlmDeferredError` with `quota_store_unavailable` when the database does not answer: a call that cannot be
    counted is not sent.
    """

    async def reserve(self, quota: ModelQuota, tokens: int) -> Reservation | RetryAt | DayExhausted:
        """Reserve one request with `tokens` (estimated input plus maximum output), committed on return.

        Every attempt needs a reservation of its own, retries included.

        Raises:
            LlmDeferredError: `limits_unknown`, when `quota.limits.are_known` is false.
        """
        ...

    async def settle(self, reservation_id: UUID, tokens: int) -> None:
        """Replace the estimate by the tokens the provider reported.

        Without a report, after a timeout or a crash, this is not called and the estimate stays counted.
        If this fails, the caller logs it and still returns the answer it has.
        """
        ...

    async def block(self, quota: ModelQuota, *, wait_s: float | None) -> None:
        """Refuse reservations because the provider did: for `wait_s` seconds, answered with `RetryAt`.

        None means the day limit: `DayExhausted` until the next midnight in `quota.limits.reset_tz`, or only
        for minutes if that midnight has just passed, because the provider's clock can be behind. The store
        computes both ends on the database's clock. An existing later block stays.
        """
        ...


# Problems of a parsed answer in our own words, to be shown to the model in the repair; empty means valid.
type Check[T] = Callable[[T], Sequence[str]]


class StructuredLlm(Protocol):
    """Asks for an answer of a given type.

    Implemented by `StructuredChat(client: ChatClient)` in `llm_gateway.structured`.
    """

    async def ask[T: BaseModel](self, key: CallKey, request: ChatRequest, out: type[T], check: Check[T]) -> T:
        """The answer, parsed as `out` and without problems according to `check`.

        `request.json_schema` must be the schema of `out`. An invalid answer is repaired once: the same
        request with the answer and its problems appended, under `key.for_repair()`.

        Raises:
            AnswerCutOffError: The text is empty or `finish_reason` is `length`, also in the repair.
            InvalidAnswerError: The repaired answer is invalid too.
            LlmDeferredError: Passed on from the client.
            StaleRecordingError: Passed on from the client.
        """
        ...

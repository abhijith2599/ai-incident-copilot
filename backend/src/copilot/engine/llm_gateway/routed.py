"""Chooses a model and gets an answer from it, within the limits of the provider and of the run."""

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Final, NamedTuple, Protocol
from uuid import UUID

from copilot.core.logging import get_logger
from copilot.engine.llm_gateway.contracts import (
    CallKey,
    ChatRequest,
    ChatResponse,
    DayExhausted,
    QuotaStore,
    Reservation,
    RetryAt,
)
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind
from copilot.engine.llm_gateway.registry import ModelQuota, ModelSpec, Provider, Registry
from copilot.engine.llm_gateway.sizes import estimate_input_tokens
from copilot.engine.llm_gateway.wire import is_same_model

_MAX_TRIES_PER_MODEL: Final = 3
_MAX_UNKNOWN_LIMITS: Final = 2
_UNNAMED_WAIT_S: Final = 60.0  # after it, every minute limit has room again
_BACKOFF_S: Final = 2.0
_SEND_TIMEOUT_S: Final = 60.0
_MIN_SEND_S: Final = 5.0  # with less time left, an attempt would only use up quota
_MIN_WAIT_S: Final = 0.05
_MIN_BLOCK_S: Final = 1.0  # a provider that suggests 0 seconds has just refused
_FINAL: Final = {
    FailureKind.REFUSED: DeferReason.REQUEST_REFUSED,
    FailureKind.TOO_LARGE: DeferReason.REQUEST_TOO_LARGE,
}
_LIMITS: Final = frozenset({FailureKind.MINUTE_LIMIT, FailureKind.UNKNOWN_LIMIT})
log = get_logger(__name__)


class Sender(Protocol):
    """One attempt at one model. Implemented by `HttpSender`."""

    def has_key(self, provider: Provider) -> bool:
        """Whether this provider can be called."""
        ...

    async def send(
        self, spec: ModelSpec, request: ChatRequest, *, timeout_s: float
    ) -> ChatResponse | CallFailure:
        """The answer or why there is none."""
        ...


class Clock(Protocol):
    """Time as this process sees it. Replaced in tests."""

    def monotonic(self) -> float:
        """Seconds since any fixed moment."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait."""
        ...


class SystemClock:
    """The real time."""

    def monotonic(self) -> float:
        """See `Clock`."""
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        """See `Clock`."""
        await asyncio.sleep(seconds)


class RunCaps(NamedTuple):
    """What all model calls of one run may use together."""

    attempts: int = 12
    seconds: float = 300.0


class _Stop(NamedTuple):
    """Why a model did not answer."""

    reason: DeferReason
    retry_at: datetime | None = None

    @property
    def rank(self) -> tuple[int, float]:
        """Lower means that starting again can help sooner."""
        if self.retry_at is not None:
            return 1, self.retry_at.timestamp()
        return (0 if self.reason is DeferReason.ATTEMPTS_USED_UP else 2), 0.0


@dataclass(slots=True)
class _Job:
    """A request on its way to one model."""

    spec: ModelSpec
    quota: ModelQuota
    request: ChatRequest
    tokens: int
    deadline: float
    tries: int = 0
    unknown_limits: int = 0


class RoutedChat:
    """The `ChatClient` that reaches the network. One instance serves one run, whose caps it counts."""

    def __init__(
        self,
        registry: Registry,
        sender: Sender,
        quotas: QuotaStore,
        *,
        caps: RunCaps | None = None,
        clock: Clock | None = None,
    ) -> None:
        """Send through `sender` what `quotas` has room for."""
        self._registry = registry
        self._sender = sender
        self._quotas = quotas
        self._clock = clock or SystemClock()
        self._attempts_left, self._seconds_left = caps or RunCaps()
        self._run_id: UUID | None = None

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        """See `ChatClient.complete`. A key of another run raises `ValueError`."""
        self._run_id = self._run_id or key.run_id
        if key.run_id != self._run_id:
            raise ValueError("a RoutedChat serves one run, or runs would share their caps")
        started = self._clock.monotonic()
        try:
            return await self._first_answer(request, started + self._seconds_left)
        finally:
            self._seconds_left -= self._clock.monotonic() - started

    async def _first_answer(self, request: ChatRequest, deadline: float) -> ChatResponse:
        stops = []
        for name in request.route.models:
            outcome = await self._ask_model(name, request, deadline)
            if isinstance(outcome, ChatResponse):
                return outcome
            log.warning("llm_model_gave_no_answer", model=name, reason=outcome.reason.value)
            stops.append(outcome)
        soonest = min(stops, key=lambda stop: stop.rank)
        raise LlmDeferredError(soonest.reason, retry_at=soonest.retry_at)

    async def _ask_model(self, name: str, request: ChatRequest, deadline: float) -> ChatResponse | _Stop:
        spec = self._registry.model(name)
        capped = min(request.max_output_tokens, spec.max_output_tokens)
        input_tokens = estimate_input_tokens(spec.provider, request)
        if not self._sender.has_key(spec.provider):
            return _Stop(DeferReason.KEY_MISSING)
        if not spec.limits.are_known:
            return _Stop(DeferReason.LIMITS_UNKNOWN)
        if input_tokens > spec.max_input_tokens_per_call:
            return _Stop(DeferReason.REQUEST_TOO_LARGE)
        job = _Job(
            spec=spec,
            quota=self._registry.quota(name),
            request=request.model_copy(update={"max_output_tokens": capped}),
            tokens=input_tokens + capped,
            deadline=deadline,
        )
        while True:
            place = await self._reserve(job)
            if isinstance(place, _Stop):
                return place
            timeout_s = min(_SEND_TIMEOUT_S, self._time_left(job))
            answer = await self._sender.send(spec, job.request, timeout_s=timeout_s)
            if isinstance(answer, ChatResponse):
                return await self._accept(job, place, answer)
            if stop := await self._after_failure(job, answer):
                return stop

    async def _reserve(self, job: _Job) -> Reservation | _Stop:
        while self._attempts_left > 0 and self._time_left(job) >= _MIN_SEND_S:
            place = await self._take_place(job)
            if isinstance(place, Reservation):
                return place
            if isinstance(place, DayExhausted):
                return _Stop(DeferReason.DAY_LIMIT, place.until)
            if place.wait_s > self._time_left(job) - _MIN_SEND_S:
                return _Stop(DeferReason.ATTEMPTS_USED_UP, place.at)
            await self._clock.sleep(max(place.wait_s, _MIN_WAIT_S))
        return _Stop(DeferReason.ATTEMPTS_USED_UP)

    async def _take_place(self, job: _Job) -> Reservation | RetryAt | DayExhausted:
        # Taken before the wait for the store, or parallel calls would all see the last attempt as free.
        self._attempts_left -= 1
        place = None
        try:
            place = await self._quotas.reserve(job.quota, job.tokens)
        finally:
            if not isinstance(place, Reservation):
                self._attempts_left += 1
        return place

    async def _accept(self, job: _Job, place: Reservation, answer: ChatResponse) -> ChatResponse | _Stop:
        if answer.input_tokens and answer.output_tokens:  # else a count is missing, and the estimate stays
            try:
                await self._quotas.settle(place.id, answer.input_tokens + answer.output_tokens)
            except LlmDeferredError:
                log.warning("llm_usage_not_settled", model=job.spec.name)
        if job.request.route.pinned and not is_same_model(job.spec, answer.served_model):
            log.warning("llm_other_model_served", model=job.spec.name)
            return _Stop(DeferReason.OTHER_MODEL_SERVED)
        return answer

    async def _after_failure(self, job: _Job, failure: CallFailure) -> _Stop | None:
        """Prepare the next attempt, or say why there is none."""
        job.tries += 1
        log.warning(
            "llm_attempt_failed",
            model=job.spec.name,
            kind=failure.kind.value,
            http_status=failure.status,
            attempt=job.tries,
        )
        if failure.kind in _FINAL:
            return _Stop(_FINAL[failure.kind])
        if failure.kind is FailureKind.DAY_LIMIT:
            return await self._end_for_the_day(job, failure)
        job.unknown_limits += failure.kind is FailureKind.UNKNOWN_LIMIT
        if failure.kind in _LIMITS:
            # Through the store, so that other runs wait as well.
            wait_s = _UNNAMED_WAIT_S if failure.wait_s is None else failure.wait_s
            await self._quotas.block(job.quota, wait_s=max(wait_s, _MIN_BLOCK_S))
        if job.tries >= _MAX_TRIES_PER_MODEL or job.unknown_limits >= _MAX_UNKNOWN_LIMITS:
            return _Stop(DeferReason.ATTEMPTS_USED_UP)
        if failure.kind not in _LIMITS:
            pause = max(_BACKOFF_S**job.tries, failure.wait_s or 0)
            if pause > self._time_left(job) - _MIN_SEND_S:
                return _Stop(DeferReason.ATTEMPTS_USED_UP)
            await self._clock.sleep(pause)
        return None

    async def _end_for_the_day(self, job: _Job, failure: CallFailure) -> _Stop:
        wait_s = None
        # Where the whole day is refilled at once, a suggested wait is about something else.
        if job.spec.provider.has_rolling_day and failure.wait_s is not None:
            wait_s = max(failure.wait_s, _MIN_BLOCK_S)
        await self._quotas.block(job.quota, wait_s=wait_s)
        # Only the store knows when the block ends, on the clock that all processes share.
        place = await self._quotas.reserve(job.quota, job.tokens)
        match place:
            case RetryAt(at=at) | DayExhausted(until=at):
                return _Stop(DeferReason.DAY_LIMIT, at)
        return _Stop(DeferReason.DAY_LIMIT)

    def _time_left(self, job: _Job) -> float:
        return job.deadline - self._clock.monotonic()

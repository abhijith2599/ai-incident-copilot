"""Counts model calls in Postgres, so that all processes together stay within a provider's limits."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, time, timedelta
from typing import Final, NamedTuple
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.core.logging import get_logger
from copilot.engine.llm_gateway.contracts import DayExhausted, Reservation, RetryAt
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.models import QuotaRow, QuotaRowKind
from copilot.engine.llm_gateway.registry import Limits, ModelQuota

MINUTE: Final = timedelta(seconds=60)
_DEADLINE_SECONDS: Final = 10.0
_COUNTED_TOKENS: Final = func.coalesce(QuotaRow.settled_tokens, QuotaRow.reserved_tokens)
log = get_logger(__name__)


class MinuteRow(NamedTuple):
    """A call of the last minute."""

    created_at: datetime
    tokens: int


class PostgresQuotaStore:
    """A `QuotaStore` on `quota_reservations`.

    A transaction lock per account and model makes "count, then insert" one step. The lock ends with the
    commit, before `reserve` returns, so nobody waits for a minute limit while holding it.
    """

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, deadline_s: float = _DEADLINE_SECONDS
    ) -> None:
        """Use `sessions`; every method gives up after `deadline_s`, waiting for the lock included.

        Closing a frozen connection can take the driver two seconds more.
        """
        self._sessions = sessions
        self._deadline_s = deadline_s

    async def reserve(self, quota: ModelQuota, tokens: int) -> Reservation | RetryAt | DayExhausted:
        """See `QuotaStore.reserve`.

        Raises:
            LlmDeferredError: Also with `request_too_large`, when `tokens` exceed a limit on their own.
        """
        if not quota.limits.are_known:
            raise LlmDeferredError(DeferReason.LIMITS_UNKNOWN)
        if any(limit is not None and tokens > limit for limit in (quota.limits.tpm, quota.limits.tpd)):
            raise LlmDeferredError(DeferReason.REQUEST_TOO_LARGE)
        return await self._run("reserve", lambda session: _reserve(session, quota, tokens))

    async def settle(self, reservation_id: UUID, tokens: int) -> None:
        """See `QuotaStore.settle`. An unknown or settled id raises `ValueError`."""
        await self._run("settle", lambda session: _settle(session, reservation_id, tokens))

    async def block(self, quota: ModelQuota, *, wait_s: float | None) -> None:
        """See `QuotaStore.block`."""
        await self._run("block", lambda session: _block(session, quota, wait_s))

    async def _run[T](self, operation: str, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
        try:
            async with asyncio.timeout(self._deadline_s), self._sessions.begin() as session:
                return await work(session)
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            # Only the type: driver messages carry the address and the values.
            failure = type(error).__name__
        log.warning("quota_store_failed", operation=operation, error=failure)
        raise LlmDeferredError(DeferReason.QUOTA_STORE_UNAVAILABLE)


async def _reserve(
    session: AsyncSession, quota: ModelQuota, tokens: int
) -> Reservation | RetryAt | DayExhausted:
    # A statement of its own: the next one must see what the previous holder of the lock committed.
    lock = func.hashtextextended(f"quota:{quota.account}:{quota.provider}:{quota.model_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(lock)))
    now = await _database_now(session)
    refusal = (
        await _blocked(session, quota, now)
        or await _day_used_up(session, quota, tokens, now)
        or await _minute_used_up(session, quota, tokens, now)
    )
    if refusal is not None:
        return refusal
    reservation = Reservation(id=uuid4(), tokens=tokens)
    await session.execute(
        insert(QuotaRow).values(
            id=reservation.id, kind=QuotaRowKind.CALL, reserved_tokens=tokens, **_owner(quota)
        )
    )
    return reservation


async def _settle(session: AsyncSession, reservation_id: UUID, tokens: int) -> None:
    statement = (
        update(QuotaRow)
        .where(
            QuotaRow.id == reservation_id,
            QuotaRow.kind == QuotaRowKind.CALL,
            QuotaRow.settled_at.is_(None),
        )
        .values(settled_tokens=tokens, settled_at=func.clock_timestamp())
        .returning(QuotaRow.id)
    )
    if (await session.execute(statement)).first() is None:
        raise ValueError("no open reservation has this id")


async def _block(session: AsyncSession, quota: ModelQuota, wait_s: float | None) -> None:
    now = await _database_now(session)
    if wait_s is None:
        kind, until = QuotaRowKind.DAY_BLOCK, day_bounds(now, quota.limits.reset_tz)[1]
    else:
        kind, until = QuotaRowKind.MINUTE_BLOCK, now + timedelta(seconds=wait_s)
    await session.execute(
        insert(QuotaRow).values(id=uuid4(), kind=kind, blocked_until=until, **_owner(quota))
    )


async def _database_now(session: AsyncSession) -> datetime:
    # Not `now()`: that is the start of the transaction, before the wait for the lock.
    now: datetime = (await session.execute(select(func.clock_timestamp()))).scalar_one()
    return now


async def _blocked(session: AsyncSession, quota: ModelQuota, now: datetime) -> RetryAt | DayExhausted | None:
    rows = await session.execute(
        select(QuotaRow.kind, QuotaRow.blocked_until)
        .where(_is_of(quota), QuotaRow.blocked_until > now)
        .order_by(QuotaRow.blocked_until)
    )
    until = {kind: end for kind, end in rows if end is not None}  # the latest of each kind
    if QuotaRowKind.DAY_BLOCK in until:
        return DayExhausted(until=until[QuotaRowKind.DAY_BLOCK])
    if QuotaRowKind.MINUTE_BLOCK in until:
        return _retry_at(until[QuotaRowKind.MINUTE_BLOCK], now)
    return None


async def _day_used_up(
    session: AsyncSession, quota: ModelQuota, tokens: int, now: datetime
) -> DayExhausted | None:
    start, end = day_bounds(now, quota.limits.reset_tz)
    statement = select(func.count(), func.coalesce(func.sum(_COUNTED_TOKENS), 0)).where(
        _is_of(quota), QuotaRow.kind == QuotaRowKind.CALL, QuotaRow.created_at >= start
    )
    calls, used = (await session.execute(statement)).one()
    limits = quota.limits
    is_full = (limits.rpd is not None and calls >= limits.rpd) or (
        limits.tpd is not None and used + tokens > limits.tpd
    )
    return DayExhausted(until=end) if is_full else None


async def _minute_used_up(
    session: AsyncSession, quota: ModelQuota, tokens: int, now: datetime
) -> RetryAt | None:
    rows = await session.execute(
        select(QuotaRow.created_at, _COUNTED_TOKENS)
        .where(_is_of(quota), QuotaRow.kind == QuotaRowKind.CALL, QuotaRow.created_at > now - MINUTE)
        .order_by(QuotaRow.created_at)
    )
    at = minute_free_at([MinuteRow(created_at, used) for created_at, used in rows], quota.limits, tokens)
    return _retry_at(at, now) if at is not None else None


def day_bounds(now: datetime, reset_tz: str) -> tuple[datetime, datetime]:
    """Start and end, in UTC, of the day around `now` in `reset_tz`. It can have 23 or 25 hours."""
    zone = ZoneInfo(reset_tz)
    today = now.astimezone(zone).date()
    start, end = (
        datetime.combine(day, time.min, zone).astimezone(UTC) for day in (today, today + timedelta(days=1))
    )
    return start, end


def minute_free_at(rows: Sequence[MinuteRow], limits: Limits, tokens: int) -> datetime | None:
    """When a call with `tokens` fits, given the calls of the last minute, oldest first; None means now."""
    calls, used = len(rows), sum(row.tokens for row in rows)
    free_at = None
    for row in rows:
        if (limits.rpm is None or calls < limits.rpm) and (limits.tpm is None or used + tokens <= limits.tpm):
            break
        free_at = row.created_at + MINUTE
        calls, used = calls - 1, used - row.tokens
    return free_at


def _retry_at(at: datetime, now: datetime) -> RetryAt:
    return RetryAt(at=at, wait_s=max((at - now).total_seconds(), 0))


def _owner(quota: ModelQuota) -> dict[str, str]:
    return {"account": quota.account, "provider": quota.provider.value, "model_id": quota.model_id}


def _is_of(quota: ModelQuota) -> ColumnElement[bool]:
    return and_(
        QuotaRow.account == quota.account,
        QuotaRow.provider == quota.provider.value,
        QuotaRow.model_id == quota.model_id,
    )

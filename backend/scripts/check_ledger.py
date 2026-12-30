"""Counts the calls of the provider check in the gateway's own quota store."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final, NamedTuple

from copilot.core.config import Settings
from copilot.core.db import create_database
from copilot.engine.llm_gateway.contracts import DayExhausted, QuotaStore, RetryAt
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from copilot.engine.llm_gateway.registry import ModelSpec, Registry

CHECK_TOKENS: Final = 50  # more than the short prompt and its answer
NO_DATABASE: Final = "WARNING: the quota database cannot be used, so these calls are NOT counted"


class Place(NamedTuple):
    """Whether a check may be sent, and whether it was counted."""

    counted: bool
    refusal: str | None = None


class CheckLedger:
    """Reserves in `store` until it turns out to be unavailable; then checks go on, clearly labelled.

    Models without known limits are checked uncounted, because this check is how limits become known.
    """

    def __init__(self, store: QuotaStore, registry: Registry) -> None:
        """Count under the account labels of `registry`."""
        self._store = store
        self._registry = registry
        self._is_available = True

    async def reserve(self, spec: ModelSpec) -> Place:
        """A place for one check of `spec`."""
        if not self._is_available or not spec.limits.are_known:
            return Place(counted=False)
        try:
            outcome = await self._store.reserve(self._registry.quota(spec.name), CHECK_TOKENS)
        except LlmDeferredError as error:
            if error.reason is not DeferReason.QUOTA_STORE_UNAVAILABLE:
                return Place(counted=False, refusal=error.reason.value)
            self._is_available = False
            print(NO_DATABASE)
            return Place(counted=False)
        match outcome:
            case RetryAt(at=at):
                return Place(counted=False, refusal=f"our minute limit is reached until {at:%H:%M:%S} UTC")
            case DayExhausted(until=until):
                return Place(
                    counted=False, refusal=f"our day limit is reached until {until:%Y-%m-%d %H:%M} UTC"
                )
        return Place(counted=True)


@asynccontextmanager
async def open_ledger(registry: Registry, settings: Settings) -> AsyncIterator[CheckLedger]:
    """A ledger on the database of the settings, reachable or not."""
    database = create_database(settings)
    try:
        yield CheckLedger(PostgresQuotaStore(database.sessions), registry)
    finally:
        await database.close()

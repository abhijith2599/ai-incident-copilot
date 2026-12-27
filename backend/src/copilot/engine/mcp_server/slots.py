"""Limits how many tools run at once, in total and per subject, so that one caller can't block the rest."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Final

import anyio

MAX_CONCURRENT_CALLS: Final = 4
MAX_CONCURRENT_PER_SUBJECT: Final = 2


@dataclass(slots=True)
class _Share:
    """The slots of one subject, kept while it has calls running or waiting."""

    slots: anyio.Semaphore = field(default_factory=lambda: anyio.Semaphore(MAX_CONCURRENT_PER_SUBJECT))
    calls: int = 0


class CallSlots:
    """Hands out slots in the order of arrival."""

    def __init__(self) -> None:
        """Start with every slot free."""
        self._total = anyio.Semaphore(MAX_CONCURRENT_CALLS)
        self._shares: dict[str, _Share] = {}

    @asynccontextmanager
    async def hold(self, subject: str) -> AsyncIterator[None]:
        """Wait for a slot and keep it for the block."""
        share = self._shares.setdefault(subject, _Share())
        share.calls += 1
        try:
            # Its own slot first: a subject's waiting calls must not queue up in front of everyone else.
            async with share.slots, self._total:
                yield
        finally:
            share.calls -= 1
            if not share.calls:
                del self._shares[subject]

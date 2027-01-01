"""When a worker has to take its lease for lost."""

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest

from copilot.core.errors import DatabaseLostError
from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.incidents import Job, JobTrigger, Lease
from copilot.worker import lease as module
from copilot.worker.lease import keep_lease
from copilot.worker.parts import WorkerParts

NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)
JOB = Job(
    id=uuid4(),
    incident_id=uuid4(),
    run_id=uuid4(),
    alert=AlertFacts(name="A", service="gateway", symptom="x", severity="page", starts_at=NOW),
    trigger=JobTrigger.ALERT,
    attempt=1,
    expires_at=NOW,
    lease_owner="one",
)


class Queue:
    """Answers one by one; the last one again and again."""

    answers: list[Lease | Exception]
    asked = 0

    def __init__(self, _: object) -> None:
        pass

    async def renew(self, _: Job, __: timedelta) -> Lease:
        Queue.asked += 1
        answer = Queue.answers.pop(0) if len(Queue.answers) > 1 else Queue.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def transaction(_: object) -> AsyncIterator[None]:
        yield

    monkeypatch.setattr(module, "transaction", transaction)
    monkeypatch.setattr(module, "PostgresJobQueue", Queue)
    monkeypatch.setattr(module, "LEASE", timedelta(seconds=0.3))
    monkeypatch.setattr(module, "RENEW_EVERY_S", 0.05)
    monkeypatch.setattr(module, "RENEW_AGAIN_S", 0.02)
    Queue.asked = 0


async def keep(*answers: Lease | Exception) -> tuple[Lease, float]:
    Queue.answers = list(answers)
    parts: Any = type("Parts", (), {"sessions": None})()
    began = time.monotonic()
    return await keep_lease(cast(WorkerParts, parts), JOB, began), time.monotonic() - began


@pytest.mark.parametrize("answer", [Lease.LOST, Lease.CANCEL_REQUESTED])
async def test_it_is_renewed_until_there_is_news(answer: Lease) -> None:
    found, _ = await keep(Lease.HELD, Lease.HELD, answer)

    assert (found, Queue.asked) == (answer, 3)


async def test_without_the_database_it_is_lost_when_it_must_be_over() -> None:
    found, seconds = await keep(DatabaseLostError())

    assert found is Lease.LOST
    assert 0.25 <= seconds < 2


async def test_a_short_failure_changes_nothing() -> None:
    found, _ = await keep(DatabaseLostError(), Lease.HELD, DatabaseLostError(), Lease.CANCEL_REQUESTED)

    assert found is Lease.CANCEL_REQUESTED

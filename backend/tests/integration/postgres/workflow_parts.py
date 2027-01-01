"""Incidents, alerts and jobs at times near now, and a small event log in place of the real one."""

from collections.abc import Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, transaction
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import (
    AlertKey,
    Event,
    EventData,
    EventKind,
    IncidentNotFoundError,
    IncidentStatus,
    Job,
    JobTrigger,
    NewJob,
)
from copilot.engine.incidents.events import EVENT_DATA
from copilot.engine.incidents.models import IncidentAlertRow, IncidentEventRow, IncidentRow, RunJobRow
from copilot.engine.incidents.queue import PostgresJobQueue
from tests.integration.postgres.logins import database_as

LEASE = timedelta(seconds=60)
ERRORS, LATENCY = "GatewayHighErrorRate", "GatewayHighLatency"
SYMPTOMS = {ERRORS: "error_rate", LATENCY: "latency"}


class RowEventLog:
    """The part of an `EventLog` that the writers need."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, incident_id: UUID, data: EventData, *, run_id: UUID | None = None) -> int:
        count = (
            update(IncidentRow)
            .where(IncidentRow.id == incident_id)
            .values(last_event=IncidentRow.last_event + 1)
            .returning(IncidentRow.last_event)
            .execution_options(synchronize_session=False)
        )
        number = await self._session.scalar(count)
        if number is None:
            raise IncidentNotFoundError
        body = data.model_dump(mode="json")
        row = {"incident_id": incident_id, "number": number, "run_id": run_id}
        await self._session.execute(insert(IncidentEventRow).values(**row, kind=data.kind.value, data=body))
        return number

    async def after(self, incident_id: UUID, number: int, limit: int = 100) -> list[Event]:
        raise NotImplementedError


def seconds_ago(seconds: float) -> datetime:
    return datetime.now(UTC) - timedelta(seconds=seconds)


class Workflow:
    """The owner's view of the database, and a connection for each login that is asked for."""

    def __init__(self) -> None:
        self.owner = create_database(get_settings())
        self._opened = AsyncExitStack()

    async def close(self) -> None:
        await self._opened.aclose()
        await self.owner.close()

    async def login(self, login: DatabaseLogin) -> Database:
        return await self._opened.enter_async_context(database_as(login))

    async def add(self, table: Any, **values: Any) -> None:
        async with transaction(self.owner.sessions) as session:
            await session.execute(insert(table).values(**values))

    async def change(self, table: Any, *where: Any, **values: Any) -> None:
        async with transaction(self.owner.sessions) as session:
            await session.execute(update(table).where(*where).values(**values))

    async def incident(self, service: str = "gateway", status: IncidentStatus = IncidentStatus.OPEN) -> UUID:
        incident_id = uuid4()
        await self.add(IncidentRow, id=incident_id, service=service, status="open")
        if status is not IncidentStatus.OPEN:
            await self.change(IncidentRow, IncidentRow.id == incident_id, status=status.value)
        return incident_id

    async def alert(self, incident_id: UUID, name: str = ERRORS, *, began: float = 90) -> AlertKey:
        key = AlertKey(fingerprint=uuid4().hex[:16], starts_at=seconds_ago(began))
        await self.add(
            IncidentAlertRow,
            fingerprint=key.fingerprint,
            starts_at=key.starts_at,
            incident_id=incident_id,
            name=name,
            symptom=SYMPTOMS[name],
            severity="page",
            after_action=False,
        )
        return key

    async def new_job(self, service: str = "gateway", **changes: Any) -> NewJob:
        """A job that may start now, with its incident and alert."""
        incident_id = await self.incident(service)
        values = {
            "incident_id": incident_id,
            "alert": await self.alert(incident_id),
            "trigger": JobTrigger.ALERT,
            "not_before": seconds_ago(1),
            "expires_at": seconds_ago(-600),
        }
        return NewJob.model_validate(values | changes)

    async def enqueue(self, job: NewJob) -> UUID:
        async with transaction(self.owner.sessions) as session:
            job_id = await PostgresJobQueue(session).enqueue(job)
        assert job_id is not None
        return job_id

    async def waiting(self, service: str = "gateway", **changes: Any) -> UUID:
        return await self.enqueue(await self.new_job(service, **changes))

    async def claimed(self, worker: str = "one", lease: timedelta = LEASE) -> Job | None:
        async with transaction(self.owner.sessions) as session:
            return await PostgresJobQueue(session).claim(worker, lease)

    async def job(self, job_id: UUID) -> RunJobRow:
        async with self.owner.sessions() as session:
            return (await session.scalars(select(RunJobRow).where(RunJobRow.id == job_id))).one()

    async def jobs(self) -> Sequence[RunJobRow]:
        async with self.owner.sessions() as session:
            return (await session.scalars(select(RunJobRow).order_by(RunJobRow.created_at))).all()

    async def ends(self) -> list[tuple[str, str | None]]:
        """How each job ended, or its status."""
        return [(job.status, job.end_code) for job in await self.jobs()]

    async def incidents(self) -> Sequence[IncidentRow]:
        async with self.owner.sessions() as session:
            return (await session.scalars(select(IncidentRow).order_by(IncidentRow.opened_at))).all()

    async def runs(self) -> Sequence[Run]:
        async with self.owner.sessions() as session:
            return (await session.scalars(select(Run).order_by(Run.created_at))).all()

    async def start_run(self, run_id: UUID, **changes: Any) -> None:
        values = {"status": "running", "scope": "live", "as_of": seconds_ago(15), "pinned": False}
        await self.add(Run, **(values | {"id": run_id, "alert": {"name": ERRORS}, "models": ["a"]} | changes))

    async def end_lease(self, job_id: UUID) -> None:
        await self.change(RunJobRow, RunJobRow.id == job_id, lease_until=seconds_ago(1))

    async def expire(self, job_id: UUID) -> None:
        times = {"not_before": seconds_ago(700), "expires_at": seconds_ago(1)}
        await self.change(RunJobRow, RunJobRow.id == job_id, **times)

    async def cancel(self, job_id: UUID) -> None:
        await self.change(RunJobRow, RunJobRow.id == job_id, cancel_requested_at=seconds_ago(0))

    async def events(self, incident_id: UUID) -> list[EventData]:
        ordered = select(IncidentEventRow.data).where(IncidentEventRow.incident_id == incident_id)
        async with self.owner.sessions() as session:
            rows = await session.scalars(ordered.order_by(IncidentEventRow.number))
            return [EVENT_DATA.validate_python(row) for row in rows]

    async def kinds(self, incident_id: UUID) -> list[EventKind]:
        return [event.kind for event in await self.events(incident_id)]

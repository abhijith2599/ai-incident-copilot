"""The queue of runs on Postgres. Not exported by the package: it needs the store of the runs.

The rows of `runs` are touched between the job and the incident, so the order of the locks stays the same.
"""

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Row, and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.agent.store.postgres import end_lost_runs
from copilot.engine.incidents.errors import LeaseLostError
from copilot.engine.incidents.jobs import (
    ACTIVE,
    MAX_ATTEMPTS,
    EndedJob,
    Job,
    JobEnd,
    JobStatus,
    JobTrigger,
    Lease,
    NewJob,
    swept_end,
)
from copilot.engine.incidents.models import IncidentAlertRow, IncidentRow, RunJobRow

_WAITING, _RUNNING = JobStatus.WAITING.value, JobStatus.RUNNING.value
_IS_ACTIVE = RunJobRow.status.in_([status.value for status in ACTIVE])
# Not `now()`, which is the start of the transaction: a lock may have been waited for since then.
_NOW = func.clock_timestamp()
_LEASE_IS_OVER = and_(RunJobRow.status == _RUNNING, RunJobRow.lease_until <= _NOW)


class PostgresJobQueue:
    """A `JobQueue` in the open transaction of its caller.

    `claim` and `sweep` also end the stored run of the attempt that was lost, as abandoned: nobody else will.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Work in `session`, which the caller commits."""
        self._session = session

    async def enqueue(self, job: NewJob) -> UUID | None:
        """See `JobQueue.enqueue`."""
        statement = (
            insert(RunJobRow)
            .values(
                id=uuid4(),
                incident_id=job.incident_id,
                alert_fingerprint=job.alert.fingerprint,
                alert_starts_at=job.alert.starts_at,
                trigger=job.trigger.value,
                requested_by=job.requested_by,
                not_before=job.not_before,
                expires_at=job.expires_at,
            )
            # Only a second active job is skipped; any other broken rule still raises.
            .on_conflict_do_nothing(
                index_elements=[RunJobRow.incident_id],
                index_where=text(f"status IN ('{_WAITING}', '{_RUNNING}')"),
            )
            .returning(RunJobRow.id)
        )
        return await self._session.scalar(statement)

    async def sweep(self) -> Sequence[EndedJob]:
        """See `JobQueue.sweep`. A row that another worker holds is left to it."""
        candidates = (
            select(
                RunJobRow.id,
                RunJobRow.incident_id,
                RunJobRow.run_id,
                RunJobRow.status,
                RunJobRow.attempts,
                RunJobRow.cancel_requested_at.is_not(None).label("is_cancelled"),
                (RunJobRow.expires_at <= _NOW).label("is_too_late"),
            )
            .where(or_(RunJobRow.status == _WAITING, _LEASE_IS_OVER))
            .order_by(RunJobRow.created_at)
            .with_for_update(key_share=True, skip_locked=True)
        )
        ended = [
            job for row in (await self._session.execute(candidates)).all() if (job := _swept(row)) is not None
        ]
        for job in ended:
            await self._session.execute(
                update(RunJobRow).where(RunJobRow.id == job.id).values(**_end_values(job.end))
            )
        await end_lost_runs(self._session, [job.run_id for job in ended if job.run_id is not None])
        return ended

    async def claim(self, worker: str, lease: timedelta) -> Job | None:
        """See `JobQueue.claim`."""
        may_start = or_(
            and_(RunJobRow.status == _WAITING, RunJobRow.not_before <= _NOW),
            and_(_LEASE_IS_OVER, RunJobRow.attempts < MAX_ATTEMPTS),
        )
        oldest = (
            select(RunJobRow.id, RunJobRow.run_id)
            .where(may_start, RunJobRow.expires_at > _NOW, RunJobRow.cancel_requested_at.is_(None))
            .order_by(RunJobRow.created_at)
            .limit(1)
            .with_for_update(key_share=True, skip_locked=True)
        )
        found = (await self._session.execute(oldest)).one_or_none()
        if found is None:
            return None
        if found.run_id is not None:
            await end_lost_runs(self._session, [found.run_id])
        await self._session.execute(
            update(RunJobRow)
            .where(RunJobRow.id == found.id)
            .values(
                status=_RUNNING,
                attempts=RunJobRow.attempts + 1,
                run_id=uuid4(),
                lease_owner=worker,
                lease_until=_NOW + lease,
            )
            .execution_options(synchronize_session=False)
        )
        return await self._load(found.id)

    async def renew(self, job: Job, lease: timedelta) -> Lease:
        """See `JobQueue.renew`. A lease of no length gives the job back: the next attempt may start."""
        statement = (
            update(RunJobRow)
            .where(*_is_held(job))
            .values(lease_until=_NOW + lease)
            .returning(RunJobRow.cancel_requested_at.is_not(None).label("is_cancelled"))
            .execution_options(synchronize_session=False)
        )
        found = (await self._session.execute(statement)).one_or_none()
        if found is None:
            return Lease.LOST
        return Lease.CANCEL_REQUESTED if found.is_cancelled else Lease.HELD

    async def finish(self, job: Job, end: JobEnd) -> None:
        """See `JobQueue.finish`."""
        statement = (
            update(RunJobRow)
            .where(*_is_held(job))
            .values(**_end_values(end))
            .returning(RunJobRow.id)
            .execution_options(synchronize_session=False)
        )
        if await self._session.scalar(statement) is None:
            raise LeaseLostError

    async def _load(self, job_id: UUID) -> Job:
        statement = (
            select(RunJobRow, IncidentAlertRow, IncidentRow.service)
            .join(
                IncidentAlertRow,
                and_(
                    IncidentAlertRow.fingerprint == RunJobRow.alert_fingerprint,
                    IncidentAlertRow.starts_at == RunJobRow.alert_starts_at,
                ),
            )
            .join(IncidentRow, IncidentRow.id == RunJobRow.incident_id)
            .where(RunJobRow.id == job_id)
            .execution_options(populate_existing=True)
        )
        job, alert, service = (await self._session.execute(statement)).one()
        return Job(
            id=job.id,
            incident_id=job.incident_id,
            run_id=job.run_id,
            alert=alert_facts(alert, service),
            trigger=JobTrigger(job.trigger),
            attempt=job.attempts,
            expires_at=job.expires_at,
            lease_owner=job.lease_owner,
        )


def alert_facts(alert: IncidentAlertRow, service: str) -> AlertFacts:
    """A stored alert as the agent gets it."""
    return AlertFacts(
        name=alert.name,
        service=service,
        symptom=alert.symptom,
        severity=alert.severity,
        starts_at=alert.starts_at,
    )


def _is_held(job: Job) -> tuple[ColumnElement[bool], ...]:
    return (
        RunJobRow.id == job.id,
        RunJobRow.run_id == job.run_id,
        RunJobRow.lease_owner == job.lease_owner,
        RunJobRow.status == _RUNNING,
        RunJobRow.lease_until > _NOW,
    )


def _swept(row: Row[UUID, UUID, UUID | None, str, int, bool, bool]) -> EndedJob | None:
    end = swept_end(
        JobStatus(row.status), row.attempts, is_cancelled=row.is_cancelled, is_too_late=row.is_too_late
    )
    if end is None:
        return None
    return EndedJob(id=row.id, incident_id=row.incident_id, run_id=row.run_id, end=end)


def _end_values(end: JobEnd) -> dict[str, object]:
    return {
        "status": end.status.value,
        "end_code": end.code,
        "finished_at": _NOW,
        "lease_owner": None,
        "lease_until": None,
    }

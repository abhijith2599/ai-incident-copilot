"""The rows behind the webhook. Every method works in the open transaction of the service."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, and_, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.actions import AFTER_ACTION, REFUSALS
from copilot.engine.actions.models import ActionExecutionRow
from copilot.engine.incidents import AlertKey, AlertNotice, IncidentStatus, JobStatus
from copilot.engine.incidents.models import IncidentAlertRow, IncidentRow, RunJobRow

_OPEN = IncidentStatus.OPEN.value


class AlertRepository:
    """Queries about incidents, alerts and the jobs that an alert must respect."""

    def __init__(self, session: AsyncSession) -> None:
        """Work in `session`."""
        self._session = session

    async def now(self) -> datetime:
        """The clock that every process shares."""
        now: datetime = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        return now

    async def knows(self, key: AlertKey) -> bool:
        """Whether this alert was taken before."""
        return bool(await self._session.scalar(select(exists().where(*_is(key)))))

    async def open_incident(self, service: str) -> tuple[UUID | None, bool]:
        """The open incident of a service and whether it is new. None: it was closed at this moment.

        An incident that is there already is not locked: the job comes first, see `engine.incidents`.
        """
        new = (
            insert(IncidentRow)
            .values(id=uuid4(), service=service, status=_OPEN)
            .on_conflict_do_nothing(
                index_elements=[IncidentRow.service], index_where=text(f"status = '{_OPEN}'")
            )
            .returning(IncidentRow.id)
        )
        if (created := await self._session.scalar(new)) is not None:
            return created, True
        known = select(IncidentRow.id).where(IncidentRow.service == service, IncidentRow.status == _OPEN)
        return await self._session.scalar(known), False

    async def is_open(self, incident_id: UUID) -> bool:
        """Final once an event was appended, which locks the incident."""
        status = select(IncidentRow.status).where(IncidentRow.id == incident_id)
        return await self._session.scalar(status) == _OPEN

    async def add_alert(self, incident_id: UUID, notice: AlertNotice, *, after_action: bool) -> bool:
        """Store an alert; False when it is there already."""
        alert = notice.alert
        statement = (
            insert(IncidentAlertRow)
            .values(
                fingerprint=notice.key.fingerprint,
                starts_at=notice.key.starts_at,
                incident_id=incident_id,
                name=alert.name,
                symptom=alert.symptom,
                severity=alert.severity,
                after_action=after_action,
            )
            .on_conflict_do_nothing(index_elements=[IncidentAlertRow.fingerprint, IncidentAlertRow.starts_at])
            .returning(IncidentAlertRow.fingerprint)
        )
        return await self._session.scalar(statement) is not None

    async def end_alert(self, key: AlertKey, ends_at: datetime) -> UUID | None:
        """Note the first end that was reported; the incident, or None for an unknown or ended alert."""
        statement = (
            update(IncidentAlertRow)
            .where(*_is(key), IncidentAlertRow.ends_at.is_(None))
            .values(ends_at=ends_at)
            .returning(IncidentAlertRow.incident_id)
            .execution_options(synchronize_session=False)
        )
        return await self._session.scalar(statement)

    async def follows_an_action(self, starts_at: datetime) -> bool:
        """Whether an action that was really carried out began within `AFTER_ACTION` before this time."""
        changed_nothing = [outcome.value for outcome in REFUSALS]
        execution = exists().where(
            ActionExecutionRow.started_at <= starts_at,
            ActionExecutionRow.started_at > starts_at - AFTER_ACTION,
            or_(ActionExecutionRow.outcome.is_(None), ActionExecutionRow.outcome.not_in(changed_nothing)),
        )
        return bool(await self._session.scalar(select(execution)))

    async def has_run(self, incident_id: UUID, since: timedelta) -> bool:
        """Whether a job is active, or ended with a report or by a person less than `since` ago.

        The lock waits for a worker that is just ending one, so the answer holds until the commit.
        """
        jobs = select(RunJobRow.status, RunJobRow.finished_at).where(RunJobRow.incident_id == incident_id)
        locked = jobs.with_for_update(read=True).subquery()
        ended = [JobStatus.DONE.value, JobStatus.CANCELLED.value]
        counts = or_(
            locked.c.finished_at.is_(None),
            and_(locked.c.status.in_(ended), locked.c.finished_at > func.clock_timestamp() - since),
        )
        return await self._session.scalar(select(func.count()).select_from(locked).where(counts)) != 0


def _is(key: AlertKey) -> tuple[ColumnElement[bool], ...]:
    return IncidentAlertRow.fingerprint == key.fingerprint, IncidentAlertRow.starts_at == key.starts_at

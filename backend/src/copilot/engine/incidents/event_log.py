"""The events of an incident on Postgres."""

from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.incidents.errors import IncidentNotFoundError
from copilot.engine.incidents.events import EVENT_CHANNEL, EVENT_DATA, Event, EventData
from copilot.engine.incidents.models import IncidentEventRow, IncidentRow


class PostgresEventLog:
    """The `EventLog` in the open transaction of the caller, who commits."""

    def __init__(self, session: AsyncSession) -> None:
        """Work in `session`."""
        self._session = session

    async def append(self, incident_id: UUID, data: EventData, *, run_id: UUID | None = None) -> int:
        """As `EventLog.append`."""
        # The update locks the incident until the commit: the next writer counts after this one is visible,
        # and a rollback gives the number back.
        number = await self._session.scalar(
            update(IncidentRow)
            .where(IncidentRow.id == incident_id)
            .values(last_event=IncidentRow.last_event + 1)
            .returning(IncidentRow.last_event)
            .execution_options(synchronize_session=False)
        )
        if number is None:
            raise IncidentNotFoundError
        await self._session.execute(
            insert(IncidentEventRow).values(
                incident_id=incident_id,
                number=number,
                run_id=run_id,
                kind=data.kind.value,
                data=data.model_dump(mode="json"),
            )
        )
        # Postgres delivers it at the commit, and never for a transaction that is rolled back.
        await self._session.execute(select(func.pg_notify(EVENT_CHANNEL, str(incident_id))))
        return number

    async def after(self, incident_id: UUID, number: int, limit: int = 100) -> list[Event]:
        """As `EventLog.after`."""
        rows = await self._session.scalars(
            select(IncidentEventRow)
            .where(IncidentEventRow.incident_id == incident_id, IncidentEventRow.number > number)
            .order_by(IncidentEventRow.number)
            .limit(limit)
        )
        return [
            Event(
                incident_id=row.incident_id,
                number=row.number,
                run_id=row.run_id,
                created_at=row.created_at,
                data=EVENT_DATA.validate_python(row.data),
            )
            for row in rows
        ]

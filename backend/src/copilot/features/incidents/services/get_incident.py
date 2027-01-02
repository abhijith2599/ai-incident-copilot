"""Everything about one incident."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.db import Database, transaction
from copilot.engine.actions import EXECUTOR_IS_OFF_AFTER
from copilot.engine.actions.rows import IncidentMoment
from copilot.engine.incidents import IncidentNotFoundError, IncidentStatus
from copilot.features.incidents import repository, views
from copilot.features.incidents.schemas import ActionView, ExecutorView, IncidentDetail


async def get_incident(database: Database, incident_id: UUID) -> IncidentDetail:
    """The incident with its alerts, runs, report and actions.

    Raises:
        IncidentNotFoundError: There is no such incident.
    """
    async with transaction(database.sessions) as session:
        row = await repository.find_incident(session, incident_id)
        if row is None:
            raise IncidentNotFoundError
        newest = await repository.find_newest_run_id(session, incident_id)
        jobs = await repository.list_jobs_with_runs(session, incident_id)
        report = next(
            (run for job, run in jobs if run is not None and run.id == newest and run.report is not None),
            None,
        )
        now = await repository.read_clock(session)
        last_seen = await repository.find_heartbeat(session)
        moment = IncidentMoment(is_open=row.status == IncidentStatus.OPEN, newest_run_id=newest, now=now)
        return IncidentDetail(
            incident=views.summary_of(row),
            executor=ExecutorView(
                is_on=last_seen is not None and now - last_seen < EXECUTOR_IS_OFF_AFTER,
                last_seen=last_seen,
            ),
            actions=await _actions(session, incident_id, moment),
            report=None if report is None else views.report_of(report.id, report.report),
            runs=[views.run_of(job, run, newest) for job, run in jobs],
            alerts=[views.alert_of(alert) for alert in await repository.list_alerts(session, incident_id)],
        )


async def _actions(session: AsyncSession, incident_id: UUID, moment: IncidentMoment) -> list[ActionView]:
    proposals = await repository.list_proposals(session, incident_id)
    return views.actions_of(
        proposals,
        moment,
        await repository.list_decisions(session, {row.run_id for row in proposals}),
        await repository.list_executions(session, {row.id for row in proposals}),
        views.recoveries_of(await repository.list_recovery_events(session, incident_id)),
    )

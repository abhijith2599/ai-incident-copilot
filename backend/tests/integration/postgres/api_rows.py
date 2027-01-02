"""Rows that the api reads, stored by the owner as their writers would, and a small job queue."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.db import Database, transaction
from copilot.engine.actions import (
    Action,
    ActionType,
    Proposal,
    ProposalContent,
    seal,
)
from copilot.engine.actions.models import ActionExecutionRow, ActionProposalRow
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import ACTIVE, NewJob
from copilot.engine.incidents.models import IncidentAlertRow, IncidentRow, RunJobRow
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic

STARTED = datetime(2026, 12, 1, 10, tzinfo=UTC)
FROM_COMMIT, TO_COMMIT = "a" * 40, "b" * 40
ROLLBACK = Action(
    type=ActionType.ROLLBACK_SERVICE, service="payments", from_commit=FROM_COMMIT, to_commit=TO_COMMIT
)
NOTHING = Action(type=ActionType.NO_ACTION)
HEALTH = RouteHealth(
    state=HealthState.UNHEALTHY,
    since=STARTED,
    until=STARTED + timedelta(minutes=1),
    worst=RouteTraffic(route="/checkout", requests=40, error_share=0.3, median_s=0.2),
)


async def add_incident(owner: Database, service: str = "gateway") -> UUID:
    incident_id = uuid4()
    async with transaction(owner.sessions) as session:
        await session.execute(insert(IncidentRow).values(id=incident_id, service=service, status="open"))
    return incident_id


async def close_incident(owner: Database, incident_id: UUID) -> None:
    async with transaction(owner.sessions) as session:
        statement = update(IncidentRow).where(IncidentRow.id == incident_id).values(status="resolved")
        await session.execute(statement)


async def add_alert(owner: Database, incident_id: UUID, starts_at: datetime = STARTED) -> str:
    fingerprint = uuid4().hex[:16]
    async with transaction(owner.sessions) as session:
        await session.execute(
            insert(IncidentAlertRow).values(
                fingerprint=fingerprint,
                starts_at=starts_at,
                incident_id=incident_id,
                name="GatewayHighErrorRate",
                symptom="error_rate",
                severity="page",
                after_action=False,
            )
        )
    return fingerprint


async def add_run(
    owner: Database, incident_id: UUID, *, report: dict[str, Any] | None = None, running: bool = False
) -> UUID:
    """A job and its run, ended with a report if one is given."""
    starts_at = STARTED + timedelta(seconds=uuid4().int % 999)
    fingerprint, run_id = await add_alert(owner, incident_id, starts_at), uuid4()
    job = {
        "id": uuid4(),
        "incident_id": incident_id,
        "alert_fingerprint": fingerprint,
        "alert_starts_at": starts_at,
        "trigger": "alert",
        "not_before": STARTED,
        "expires_at": STARTED + timedelta(minutes=10),
        "attempts": 1,
        "run_id": run_id,
    }
    if running or report is None:
        job |= {"status": "running", "lease_owner": "w", "lease_until": func.clock_timestamp()}
    else:
        job |= {"status": "done", "finished_at": func.clock_timestamp()}
    async with transaction(owner.sessions) as session:
        await session.execute(insert(Run).values(**_run_values(run_id, report)))
        await session.execute(insert(RunJobRow).values(**job))
    return run_id


def _run_values(run_id: UUID, report: dict[str, Any] | None) -> dict[str, Any]:
    status = "running" if report is None else report["status"]
    return {
        "id": run_id,
        "status": status,
        "scope": "live",
        "as_of": STARTED + timedelta(hours=1),
        "pinned": False,
        "alert": {},
        "models": ["model-a"],
        "report": report,
        "finished_at": None if report is None else func.clock_timestamp(),
    }


async def add_proposals(
    owner: Database,
    incident_id: UUID,
    run_id: UUID,
    actions: tuple[Action, ...] = (ROLLBACK, NOTHING),
    *,
    lifetime: timedelta = timedelta(minutes=14),
) -> list[Proposal]:
    async with transaction(owner.sessions) as session:
        now = (await session.scalars(select(func.clock_timestamp()))).one()
        proposals = [
            seal(
                ProposalContent(
                    id=uuid4(),
                    incident_id=incident_id,
                    run_id=run_id,
                    action=action,
                    recommended=position == 0,
                    as_of=STARTED,
                    expires_at=now + lifetime,
                    health=HEALTH,
                )
            )
            for position, action in enumerate(actions)
        ]
        for position, proposal in enumerate(proposals, start=1):
            await _store(session, proposal, position)
    return proposals


async def _store(session: AsyncSession, proposal: Proposal, position: int) -> None:
    body = proposal.model_dump(
        mode="json", include={"action", "later_releases", "restored_value", "health", "scan"}
    )
    await session.execute(
        insert(ActionProposalRow).values(
            id=proposal.id,
            incident_id=proposal.incident_id,
            run_id=proposal.run_id,
            position=position,
            recommended=proposal.recommended,
            body=body,
            sha256=proposal.sha256,
            as_of=proposal.as_of,
            expires_at=proposal.expires_at,
        )
    )


async def add_execution(owner: Database, proposal: Proposal) -> None:
    async with transaction(owner.sessions) as session:
        await session.execute(
            insert(ActionExecutionRow).values(action_id=proposal.id, sha256=proposal.sha256)
        )


class SmallQueue:
    """Only `enqueue` of a `JobQueue`, with the rights of whoever opened the session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, job: NewJob) -> UUID | None:
        active = select(RunJobRow.id).where(
            RunJobRow.incident_id == job.incident_id,
            RunJobRow.status.in_([status.value for status in ACTIVE]),
        )
        if (await self._session.scalar(active)) is not None:
            return None
        job_id = uuid4()
        await self._session.execute(
            insert(RunJobRow).values(
                id=job_id,
                incident_id=job.incident_id,
                alert_fingerprint=job.alert.fingerprint,
                alert_starts_at=job.alert.starts_at,
                trigger=job.trigger.value,
                requested_by=job.requested_by,
                not_before=job.not_before,
                expires_at=job.expires_at,
            )
        )
        return job_id

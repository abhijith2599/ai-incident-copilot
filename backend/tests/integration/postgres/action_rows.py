"""An incident with a finished run and one offer, as the other processes leave it for the executor."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update

from copilot.core.db import Database, transaction
from copilot.engine.actions import ActionType, Proposal, ProposalContent, seal
from copilot.engine.actions.models import ActionDecisionRow, ActionExecutionRow, ActionProposalRow
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import EVENT_DATA, EventData
from copilot.engine.incidents.models import IncidentAlertRow, IncidentEventRow, IncidentRow, RunJobRow
from tests.integration.postgres.workflow_rows import ALERT, ENDED, INCIDENT, JOB, RUN
from tests.unit.engine.actions.parts import content
from tests.unit.executor.fakes import proposal

_IN_BODY = {"action", "later_releases", "restored_value", "health", "scan"}


@dataclass(frozen=True)
class Offer:
    """What is stored; change it with `but`."""

    kind: ActionType = ActionType.ROLLBACK_SERVICE
    decision: bool | None = True
    age: timedelta = timedelta(minutes=1)
    service: str = "gateway"  # there is one open incident per service

    def but(self, **changes: Any) -> "Offer":
        return replace(self, **changes)

    async def store(self, owner: Database) -> Proposal:
        """As the owner, who may choose every time."""
        made_at = datetime.now(UTC) - self.age
        sealed = self._sealed(made_at)
        async with transaction(owner.sessions) as session:
            await session.execute(insert(Run).values(**RUN | {"id": sealed.run_id}))
            await session.execute(
                insert(IncidentRow).values(**INCIDENT | {"id": sealed.incident_id, "service": self.service})
            )
            alert = {"incident_id": sealed.incident_id, "fingerprint": uuid4().hex[:16]}
            await session.execute(insert(IncidentAlertRow).values(**ALERT | alert))
            job: dict[str, Any] = {"id": uuid4(), "run_id": sealed.run_id, "incident_id": sealed.incident_id}
            job["alert_fingerprint"] = alert["fingerprint"]
            await session.execute(insert(RunJobRow).values(**JOB | ENDED | job))
            await session.execute(insert(ActionProposalRow).values(**_row(sealed), created_at=made_at))
            if self.decision is not None:
                await session.execute(insert(ActionDecisionRow).values(**_decision(sealed, self.decision)))
        return sealed

    def _sealed(self, made_at: datetime) -> Proposal:
        ids: dict[str, Any] = {"id": uuid4(), "incident_id": uuid4(), "run_id": uuid4()}
        ids["expires_at"] = made_at + timedelta(minutes=15)
        if self.kind is ActionType.NO_ACTION:
            return seal(content(action={"type": self.kind}, **ids))
        return proposal(self.kind, **ids)


def _row(sealed: Proposal) -> dict[str, Any]:
    columns = sealed.model_dump(include=set(ProposalContent.model_fields) - _IN_BODY)
    body = sealed.model_dump(mode="json", include=_IN_BODY)
    return columns | {"body": body, "position": 1, "sha256": sealed.sha256}


def _decision(sealed: Proposal, approved: bool) -> dict[str, Any]:
    return {
        "action_id": sealed.id,
        "run_id": sealed.run_id,
        "approved": approved,
        "sha256": sealed.sha256,
        "decided_by": "someone",
    }


async def close_incident(owner: Database, incident_id: UUID) -> None:
    async with transaction(owner.sessions) as session:
        await session.execute(
            update(IncidentRow).where(IncidentRow.id == incident_id).values(status="resolved")
        )


async def start_newer_run(owner: Database, incident_id: UUID) -> None:
    async with transaction(owner.sessions) as session:
        alert = await session.scalar(
            select(IncidentAlertRow.fingerprint).where(IncidentAlertRow.incident_id == incident_id)
        )
        job = {"id": uuid4(), "run_id": uuid4(), "incident_id": incident_id, "alert_fingerprint": alert}
        await session.execute(insert(RunJobRow).values(**JOB | ENDED | job))


async def outcomes(owner: Database) -> dict[UUID, str | None]:
    async with transaction(owner.sessions) as session:
        rows = await session.execute(select(ActionExecutionRow.action_id, ActionExecutionRow.outcome))
        return dict(rows.all())


async def events(owner: Database, incident_id: UUID) -> list[EventData]:
    async with transaction(owner.sessions) as session:
        rows = await session.scalars(
            select(IncidentEventRow.data)
            .where(IncidentEventRow.incident_id == incident_id)
            .order_by(IncidentEventRow.number)
        )
        return [EVENT_DATA.validate_python(data) for data in rows]

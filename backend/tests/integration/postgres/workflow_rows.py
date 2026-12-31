"""One valid row of every workflow table, in the order of their foreign keys."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, insert, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from copilot.core.db import Base
from copilot.engine.actions.models import (
    ActionDecisionRow,
    ActionExecutionRow,
    ActionProposalRow,
    ExecutorHeartbeatRow,
)
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents.models import IncidentAlertRow, IncidentEventRow, IncidentRow, RunJobRow
from copilot.features.access.models import ApiTokenRow

Values = dict[str, Any]
INCIDENT_ID, JOB_ID, RUN_ID, ACTION_ID, OTHER_ID = (
    UUID(f"00000000-0000-4000-8000-00000000000{n}") for n in range(1, 6)
)
THEN = datetime(2026, 12, 1, 10, tzinfo=UTC)
FAR = datetime(2100, 1, 1, tzinfo=UTC)
SHA = "0" * 64

SOON = func.clock_timestamp() + timedelta(minutes=14)  # an offer lasts 15 minutes at most

INCIDENT: Values = {"id": INCIDENT_ID, "service": "gateway", "status": "open"}
ALERT: Values = {
    "fingerprint": "0123456789abcdef",
    "starts_at": THEN,
    "incident_id": INCIDENT_ID,
    "name": "GatewayHighLatency",
    "symptom": "latency",
    "severity": "page",
    "after_action": False,
}
JOB: Values = {
    "id": JOB_ID,
    "incident_id": INCIDENT_ID,
    "alert_fingerprint": ALERT["fingerprint"],
    "alert_starts_at": THEN,
    "trigger": "alert",
    "not_before": THEN,
    "expires_at": THEN + timedelta(minutes=10),
}
RUNNING: Values = {
    "status": "running",
    "attempts": 1,
    "run_id": RUN_ID,
    "lease_owner": "worker-1",
    "lease_until": FAR,
}
ENDED: Values = {"status": "done", "attempts": 1, "run_id": RUN_ID, "finished_at": THEN}
EVENT: Values = {
    "incident_id": INCIDENT_ID,
    "number": 1,
    "kind": "incident_opened",
    "data": {"kind": "incident_opened", "service": "gateway"},
}
RUN: Values = {
    "id": RUN_ID,
    "status": "running",
    "scope": "live",
    "as_of": THEN,
    "pinned": False,
    "alert": {},
    "models": ["model-a"],
}
PROPOSAL: Values = {
    "id": ACTION_ID,
    "incident_id": INCIDENT_ID,
    "run_id": RUN_ID,
    "position": 1,
    "recommended": True,
    "body": {"action": {"type": "no_action"}},
    "sha256": SHA,
    "as_of": THEN,
    "expires_at": SOON,
}
DECISION: Values = {
    "action_id": ACTION_ID,
    "run_id": RUN_ID,
    "approved": True,
    "sha256": SHA,
    "decided_by": "someone",
}
EXECUTION: Values = {"action_id": ACTION_ID, "sha256": SHA}
TOKEN: Values = {"sha256": SHA, "name": "laptop", "role": "viewer", "expires_at": FAR}
HEARTBEAT: Values = {"id": 1, "last_seen": THEN}

ROWS: tuple[tuple[type[Base], Values], ...] = (
    (Run, RUN),
    (IncidentRow, INCIDENT),
    (IncidentAlertRow, ALERT),
    (RunJobRow, JOB),
    (IncidentEventRow, EVENT),
    (ActionProposalRow, PROPOSAL),
    (ActionDecisionRow, DECISION),
    (ActionExecutionRow, EXECUTION),
    (ApiTokenRow, TOKEN),
    (ExecutorHeartbeatRow, HEARTBEAT),
)


async def add_rows(session: AsyncSession, before: type[Base] | None = None) -> None:
    """Store every row, or those in front of the table `before`."""
    for table, values in ROWS:
        if table is before:
            return
        if table is IncidentEventRow:
            await session.execute(update(IncidentRow).values(last_event=1))
        await session.execute(insert(table).values(**values))


@pytest.fixture
async def session(migrated_database: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(migrated_database)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()

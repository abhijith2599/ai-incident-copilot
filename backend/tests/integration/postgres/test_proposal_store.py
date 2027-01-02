"""Proposals as the worker stores them."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import create_database, transaction
from copilot.engine.actions import (
    PROPOSAL_LIFETIME,
    Action,
    ActionType,
    NewProposals,
    Option,
    Release,
    Scan,
    ScanState,
)
from copilot.engine.actions.models import ActionProposalRow
from copilot.engine.actions.postgres import PostgresProposalStore
from copilot.engine.actions.rows import proposal_of
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.incidents.models import IncidentRow
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic
from tests.integration.postgres.logins import database_as
from tests.unit.engine.agent.parts import ROUTE, run_request
from tests.unit.engine.agent.run_store_contract import report

pytestmark = pytest.mark.integration

THEN = run_request().alert.starts_at
ROLLBACK = Option(
    action=Action(
        type=ActionType.ROLLBACK_SERVICE, service="payments", from_commit="b" * 40, to_commit="a" * 40
    ),
    recommended=True,
    later_releases=(Release(commit="c" * 40, deployed_at=THEN),),
)
OPTIONS = (ROLLBACK, Option(action=Action(type=ActionType.NO_ACTION)))
WORST = RouteTraffic(route="/checkout", requests=40, error_share=1 / 3, median_s=0.1)
HEALTH = RouteHealth(state=HealthState.UNHEALTHY, since=THEN, until=THEN + timedelta(minutes=1), worst=WORST)


async def test_what_the_worker_stores_reads_back_with_the_same_hash(migrated_database: str) -> None:
    request = run_request()
    new = NewProposals(
        incident_id=uuid4(),
        run_id=request.run_id,
        as_of=request.as_of,
        options=OPTIONS,
        health=HEALTH,
        scan=Scan(state=ScanState.FLAGGED, evidence_ids=("ev_0000000000000000",)),
    )
    owner = create_database(get_settings())
    async with transaction(owner.sessions) as session:  # the webhook makes the incident, not the worker
        session.add(IncidentRow(id=new.incident_id, service="gateway", status="open"))
    await owner.close()

    async with database_as(DatabaseLogin.WORKER) as database:
        runs = PostgresRunStore(database.sessions)
        await runs.start(request, ROUTE)
        async with transaction(database.sessions) as session:
            with pytest.raises(ValueError, match="report"):
                await PostgresProposalStore(session).propose(new)
        await runs.finish(request.run_id, RunStatus.NOT_DIAGNOSED, report=report())

        async with transaction(database.sessions) as session:
            stored = await PostgresProposalStore(session).propose(new)
        async with transaction(database.sessions) as session:
            rows = await session.scalars(select(ActionProposalRow).order_by(ActionProposalRow.position))
            read = tuple(proposal_of(row) for row in rows)
            now = (await session.execute(select(func.clock_timestamp()))).scalar_one()

    assert read == stored
    assert all(item.is_intact for item in read)
    assert [item.action for item in read] == [option.action for option in OPTIONS]
    assert [item.recommended for item in read] == [True, False]
    assert PROPOSAL_LIFETIME - timedelta(seconds=30) < read[0].expires_at - now <= PROPOSAL_LIFETIME

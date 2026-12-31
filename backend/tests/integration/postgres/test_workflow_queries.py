"""Which run is the newest, and that a proposal keeps its hash in the database."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import cast, insert, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.actions import Proposal, Scan, ScanState, seal
from copilot.engine.incidents.models import RunJobRow, newest_run_id
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic
from tests.integration.postgres.workflow_rows import ENDED, INCIDENT_ID, JOB, THEN, add_rows, session
from tests.unit.engine.actions.parts import content

__all__ = ["session"]  # a fixture
pytestmark = pytest.mark.integration


async def test_the_newest_run_is_the_last_one_that_was_not_skipped(session: AsyncSession) -> None:
    await add_rows(session, before=RunJobRow)
    first, cancelled, skipped = uuid4(), uuid4(), uuid4()

    async def newest() -> UUID | None:
        return (await session.execute(select(newest_run_id(INCIDENT_ID)))).scalar_one()

    async def end(run_id: UUID, **change: Any) -> UUID | None:
        ended = JOB | ENDED | {"id": uuid4(), "run_id": run_id}
        await session.execute(insert(RunJobRow).values(**ended | change))
        return await newest()

    assert await newest() is None
    assert await end(first) == first
    assert await end(cancelled, status="cancelled") == cancelled
    # A request over the cap: no model was asked, so the options from before stay valid.
    assert await end(skipped, status="skipped", end_code="over_cap") == cancelled
    await session.execute(insert(RunJobRow).values(**JOB))  # waiting, without a run
    assert await newest() == cancelled


async def test_a_proposal_reads_back_with_the_same_hash(session: AsyncSession) -> None:
    traffic = RouteTraffic(route="/checkout", requests=33, error_share=1 / 3, median_s=1e-07)
    health = RouteHealth(state=HealthState.UNHEALTHY, since=THEN, until=THEN, worst=traffic)
    scan = Scan(state=ScanState.FLAGGED, evidence_ids=("ev_0123456789abcdef",))
    stored = seal(content(health=health, scan=scan)).model_dump(mode="json")

    read = (await session.execute(select(cast(literal(stored, JSONB), JSONB)))).scalar_one()

    assert Proposal.model_validate(read).is_intact

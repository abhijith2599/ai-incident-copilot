"""The stores of the earlier phases work with the rights that their process will have."""

from datetime import timedelta
from uuid import uuid4

import pytest

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import create_database
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.llm_gateway.contracts import Reservation
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from copilot.engine.mcp_server.audit import PostgresAuditLog
from copilot.engine.mcp_server.contracts import AuditError
from copilot.engine.recorder import PostgresRecordingStore
from tests.integration.postgres.audit_rows import read_calls
from tests.integration.postgres.logins import database_as
from tests.integration.postgres.quota_rows import quota
from tests.unit.engine.agent.parts import ROUTE, run_request
from tests.unit.engine.agent.run_store_contract import evidence, report
from tests.unit.engine.mcp_server.audit_contract import allowed_call, ok_result

pytestmark = pytest.mark.integration


async def test_the_worker_can_run_the_agent(migrated_database: str) -> None:
    async with database_as(DatabaseLogin.WORKER) as database:
        store, killed, finished = PostgresRunStore(database.sessions), run_request(), run_request()
        for request in (killed, finished):
            await store.start(request, ROUTE)
        await store.add_evidence(finished.run_id, [evidence(1)])
        await store.finish(finished.run_id, RunStatus.NOT_DIAGNOSED, report=report())
        assert await store.close_abandoned(timedelta()) == 1
        assert await store.load_end(killed.run_id) == (RunStatus.DEFERRED, "abandoned")

        limits = PostgresQuotaStore(database.sessions)
        reserved = await limits.reserve(quota(rpm=5, rpd=5, tpm=1000), 100)
        assert isinstance(reserved, Reservation)
        await limits.settle(reserved.id, 50)
        await limits.block(quota(rpm=5, rpd=5, tpm=1000), wait_s=1)

        assert await PostgresRecordingStore(database.sessions).load(finished.run_id) == []


async def test_the_tool_server_can_write_its_audit_log(migrated_database: str) -> None:
    call = allowed_call()
    async with database_as(DatabaseLogin.MCP) as database:
        log = PostgresAuditLog(database.sessions)
        await log.check()
        await log.record(call)
        await log.finish(call.id, ok_result())
        with pytest.raises(AuditError):
            await log.finish(uuid4(), ok_result())
    owner = create_database(get_settings())

    assert await read_calls(owner) == {call.id: (call, ok_result())}
    await owner.close()

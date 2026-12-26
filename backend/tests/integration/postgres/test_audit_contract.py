from collections.abc import AsyncIterator
from functools import partial

import pytest

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.mcp_server.audit import PostgresAuditLog
from tests.integration.postgres.audit_rows import read_calls
from tests.unit.engine.mcp_server.audit_contract import AuditLogContract, Harness

pytestmark = pytest.mark.integration

# Behaviour is tested here, deadlines in test_audit_failures: 200 writes at once take longer than one
# call may, on a laptop running Postgres in Docker.
PATIENT_SECONDS = 60.0


@pytest.fixture
async def audit(migrated_database: str) -> AsyncIterator[Harness]:
    database = create_database(get_settings(), timeout_s=PATIENT_SECONDS)
    log = PostgresAuditLog(database.sessions, deadline_s=PATIENT_SECONDS)
    yield Harness(log, partial(read_calls, database))
    await log.close()
    await database.close()


class TestPostgresAuditLog(AuditLogContract):
    pass

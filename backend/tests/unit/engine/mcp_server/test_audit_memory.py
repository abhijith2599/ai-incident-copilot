from uuid import UUID

import pytest

from copilot.engine.mcp_server.audit import InMemoryAuditLog
from tests.unit.engine.mcp_server.audit_contract import AuditLogContract, Harness, Stored, allowed_call


@pytest.fixture
def audit() -> Harness:
    log = InMemoryAuditLog()

    async def stored() -> dict[UUID, Stored]:
        return {call.id: (call, result) for call, result in log.entries()}

    return Harness(log, stored)


class TestInMemoryAuditLog(AuditLogContract):
    async def test_stored_arguments_do_not_follow_later_changes(self) -> None:
        log = InMemoryAuditLog()
        call = allowed_call()
        await log.record(call)
        assert call.arguments is not None

        call.arguments["contains"] = "changed"
        returned = log.entries()[0][0].arguments
        assert returned is not None
        returned["service"] = "changed"

        stored = log.entries()[0][0].arguments
        assert stored is not None
        assert (stored["contains"], stored["service"]) == ("timeout", "gateway")

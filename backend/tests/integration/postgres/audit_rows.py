"""Reads `tool_calls` back into the contract types."""

from uuid import UUID

from sqlalchemy import select

from copilot.core.db import Database
from copilot.engine.mcp_server.audit import ToolCall
from copilot.engine.mcp_server.contracts import Caller, CallResult, RejectedInput, ToolCallRecord
from tests.unit.engine.mcp_server.audit_contract import Stored


def _record(row: ToolCall) -> ToolCallRecord:
    rejected = None
    if row.rejected_size is not None:
        rejected = RejectedInput(size=row.rejected_size, sha256=row.rejected_sha256 or "")
    claims = {"sub": row.subject, "role": row.role, "scope": row.scope, "jti": row.jti, "run_id": row.run_id}
    return ToolCallRecord.model_validate(
        {
            "id": row.id,
            "called_at": row.called_at,
            "caller": Caller.from_claims(claims),
            "tool": row.tool,
            "decision": row.decision,
            "arguments": row.arguments,
            "rejected": rejected,
        }
    )


def _result(row: ToolCall) -> CallResult | None:
    if row.outcome is None:
        return None
    return CallResult.model_validate({name: getattr(row, name) for name in CallResult.model_fields})


async def read_calls(database: Database) -> dict[UUID, Stored]:
    async with database.sessions() as session:
        rows = (await session.scalars(select(ToolCall))).all()
    return {row.id: (_record(row), _result(row)) for row in rows}

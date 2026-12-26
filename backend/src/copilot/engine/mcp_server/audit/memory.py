"""The audit log in memory, for tests and replay. It refuses whatever the database would refuse."""

from typing import Final
from uuid import UUID

from copilot.engine.mcp_server.contracts import AuditError, CallResult, DecisionCode, ToolCallRecord

_MAX_BIGINT: Final = 2**63 - 1


class InMemoryAuditLog:
    """Keeps calls in the order they were recorded."""

    def __init__(self) -> None:
        """Start empty."""
        self._calls: dict[UUID, ToolCallRecord] = {}
        self._results: dict[UUID, CallResult] = {}

    async def record(self, call: ToolCallRecord) -> None:
        """Store a copy of the call; raise `AuditError` for a repeated id or unstorable text."""
        size = call.rejected.size if call.rejected else 0
        if call.id in self._calls or size > _MAX_BIGINT or not _is_storable([call.tool, call.arguments]):
            raise AuditError("audit record failed")
        self._calls[call.id] = call.model_copy(deep=True)

    async def finish(self, call_id: UUID, result: CallResult) -> None:
        """Add the outcome; raise `AuditError` for an unknown, refused or finished call."""
        call = self._calls.get(call_id)
        if (
            call is None
            or call.decision is not DecisionCode.ALLOWED
            or call_id in self._results
            or max(result.duration_ms, result.chars) > _MAX_BIGINT
        ):
            raise AuditError("audit finish failed")
        self._results[call_id] = result

    def entries(self) -> list[tuple[ToolCallRecord, CallResult | None]]:
        """Every call with its outcome, if it has one; changing the copies changes nothing stored."""
        return [(call.model_copy(deep=True), self._results.get(key)) for key, call in self._calls.items()]


def _is_storable(value: object) -> bool:
    # Postgres text and jsonb refuse NUL and unpaired surrogates.
    if isinstance(value, str):
        return "\x00" not in value and not any("\ud800" <= char <= "\udfff" for char in value)
    if isinstance(value, dict):
        return all(_is_storable(item) for pair in value.items() for item in pair)
    if isinstance(value, list | tuple):
        return all(_is_storable(item) for item in value)
    return True

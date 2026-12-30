"""The tables `runs` and `evidence`."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base, one_of
from copilot.engine.agent.contracts import REPORTED, RunStatus
from copilot.engine.agent.report import STOP_CODE_PATTERN
from copilot.engine.mcp_server.contracts import (
    EVIDENCE_ID_PATTERN,
    LIVE_SCOPE,
    MAX_TOOL_CHARS,
    PRINTABLE_PATTERN,
    SNAPSHOT_SCOPE_PATTERN,
)

_RUN_CHECKS = {
    "status": one_of("status", RunStatus),
    "scope": f"scope = '{LIVE_SCOPE}' OR scope ~ '{SNAPSHOT_SCOPE_PATTERN}'",
    "alert": "jsonb_typeof(alert) = 'object'",
    "models": "jsonb_typeof(models) = 'array' AND jsonb_array_length(models) > 0",
    "report": "jsonb_typeof(report) = 'object'",
    "finished": f"(status = '{RunStatus.RUNNING}') = (finished_at IS NULL)",
    "report_fits_status": f"({one_of('status', (s for s in RunStatus if s in REPORTED))}) "
    "= (report IS NOT NULL)",
    "stop_code": f"stop_code ~ '{STOP_CODE_PATTERN}'",
    "stop_code_fits_status": f"(status IN ('{RunStatus.DEFERRED}', '{RunStatus.FAILED}')) "
    "= (stop_code IS NOT NULL)",
    "retry_at_only_if_deferred": f"retry_at IS NULL OR status = '{RunStatus.DEFERRED}'",
}
_EVIDENCE_CHECKS = {
    "evidence_id": f"evidence_id ~ '{EVIDENCE_ID_PATTERN}'",
    "position": "position > 0",
    "tool": f"char_length(tool) <= {MAX_TOOL_CHARS} AND tool ~ '{PRINTABLE_PATTERN}'",
    "arguments": "jsonb_typeof(arguments) = 'object'",
    "status": "status IN ('ok', 'unavailable')",
}


class Run(Base):
    """One run of the agent."""

    __tablename__ = "runs"
    __table_args__ = tuple(CheckConstraint(condition, name=name) for name, condition in _RUN_CHECKS.items())

    id: Mapped[UUID] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text)
    stop_code: Mapped[str | None] = mapped_column(Text)  # why there is no report
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scope: Mapped[str] = mapped_column(Text)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    pinned: Mapped[bool] = mapped_column(Boolean)
    # Any: `AlertFacts` and `RunReport` as JSON. A None is SQL NULL, not JSON null.
    alert: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    models: Mapped[list[str]] = mapped_column(JSONB(none_as_null=True))  # aliases of the route, in order
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class EvidenceRow(Base):
    """An answer of the tool server to a run. The same answer is kept once, at its first position."""

    __tablename__ = "evidence"
    __table_args__ = (
        *(CheckConstraint(condition, name=name) for name, condition in _EVIDENCE_CHECKS.items()),
        UniqueConstraint("run_id", "position"),
    )

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    evidence_id: Mapped[str] = mapped_column(Text, primary_key=True)
    position: Mapped[int] = mapped_column(Integer)  # from 1, in the order of the requests
    tool: Mapped[str] = mapped_column(Text)
    # Any: the shape depends on the tool.
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    asked_by_model: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)

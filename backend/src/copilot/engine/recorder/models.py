"""The table `llm_calls`: one row per answered model call of a run."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSON, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base
from copilot.engine.llm_gateway.contracts import NODE_PATTERN, SHA256_PATTERN

_CHECKS = {
    "node": f"node ~ '{NODE_PATTERN}'",
    "seq": "seq > 0",
    "request": "json_typeof(request) = 'object'",
    "request_sha256": f"request_sha256 ~ '{SHA256_PATTERN}'",
    "response": "json_typeof(response) = 'object'",
    "response_sha256": f"response_sha256 ~ '{SHA256_PATTERN}'",
    "model_settings": "jsonb_typeof(model_settings) = 'object'",
}


class LlmCall(Base):
    """A `RecordedCall`.

    `run_id` references a table of the agent, which this package may not import: whoever writes here must
    have imported `copilot.engine.agent.store.models`, or SQLAlchemy cannot find the table.
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        *(CheckConstraint(condition, name=name) for name, condition in _CHECKS.items()),
        UniqueConstraint("run_id", "seq"),
    )

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    node: Mapped[str] = mapped_column(Text, primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    # JSON, not JSONB: a model can answer with a NUL or half a surrogate pair, and JSONB refuses both.
    # Any: `ChatRequest` and `ChatResponse` as JSON.
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    request_sha256: Mapped[str] = mapped_column(Text)
    response: Mapped[dict[str, Any]] = mapped_column(JSON)
    response_sha256: Mapped[str] = mapped_column(Text)
    model_settings: Mapped[dict[str, Any]] = mapped_column(JSONB)

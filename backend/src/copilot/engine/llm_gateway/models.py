"""The table `quota_reservations`: every attempt to call a model, and the blocks a provider imposed."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base, one_of
from copilot.engine.llm_gateway.registry import Provider


class QuotaRowKind(StrEnum):
    """What a row stands for. Only `call` rows count against the limits."""

    CALL = "call"
    MINUTE_BLOCK = "minute_block"
    DAY_BLOCK = "day_block"


_CHECKS = {
    "account": "account ~ '^[a-z][a-z0-9-]{0,31}$'",
    "provider": one_of("provider", Provider),
    "model_id": "char_length(model_id) BETWEEN 1 AND 200",
    "kind": one_of("kind", QuotaRowKind),
    "tokens_only_for_calls": f"(kind = '{QuotaRowKind.CALL}') = (reserved_tokens IS NOT NULL)",
    "until_only_for_blocks": f"(kind = '{QuotaRowKind.CALL}') = (blocked_until IS NULL)",
    "reserved_tokens": "reserved_tokens > 0",
    "settled_tokens": "settled_tokens >= 0",
    "settled_complete": "(settled_tokens IS NULL) = (settled_at IS NULL)",
    "settled_only_for_calls": f"settled_at IS NULL OR kind = '{QuotaRowKind.CALL}'",
}


class QuotaRow(Base):
    """One attempt or one block. The tokens that count are the settled ones, else the reserved ones."""

    __tablename__ = "quota_reservations"
    __table_args__ = (
        *(CheckConstraint(condition, name=name) for name, condition in _CHECKS.items()),
        Index(
            "ix_quota_reservations_account_provider_model_id_created_at",
            "account",
            "provider",
            "model_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    account: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    model_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    # Not `now()`: that is the start of the transaction, which may have waited for the lock since then.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    reserved_tokens: Mapped[int | None] = mapped_column(BigInteger)
    settled_tokens: Mapped[int | None] = mapped_column(BigInteger)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

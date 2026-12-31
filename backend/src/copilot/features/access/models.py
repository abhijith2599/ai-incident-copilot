"""The table `api_tokens`. Only the owner of the database writes it, and only the api reads it."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base, one_of
from copilot.engine.actions import PERSON_PATTERN, SHA256_PATTERN
from copilot.features.access.schemas import ApiRole

_CHECKS = {
    "sha256": f"sha256 ~ '{SHA256_PATTERN}'",
    "name": f"name ~ '{PERSON_PATTERN}'",
    "role": one_of("role", ApiRole),
    "expires_later": "expires_at > created_at",
}


class ApiTokenRow(Base):
    """An `ApiToken`."""

    __tablename__ = "api_tokens"
    __table_args__ = (
        *(CheckConstraint(condition, name=name) for name, condition in _CHECKS.items()),
        # A name stands in every decision, so only one token at a time may have it.
        Index("ix_api_tokens_name_valid", "name", unique=True, postgresql_where=text("revoked_at IS NULL")),
    )

    sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

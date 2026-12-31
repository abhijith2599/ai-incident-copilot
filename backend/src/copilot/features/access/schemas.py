"""Who may use the api. The tokens of the tool server are something else and are not accepted here."""

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import model_validator

from copilot.engine.actions import Person, Sha256
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime


class ApiRole(StrEnum):
    """What a token may do. A responder may do everything that a viewer may."""

    VIEWER = "viewer"  # read
    RESPONDER = "responder"  # also decide, ask for a run and cancel one


class ApiToken(FrozenModel):
    """A stored token, of which only the hash is kept. Made by a command (2b), read by the api only."""

    sha256: Sha256
    name: Person  # one token per name is valid; it becomes `decided_by`
    role: ApiRole
    created_at: UtcDatetime
    expires_at: UtcDatetime
    revoked_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _expires_after_it_was_made(self) -> Self:
        if self.expires_at <= self.created_at:
            raise ValueError("a token must expire after it was made")
        return self

    def is_valid(self, now: datetime) -> bool:
        """Whether it opens anything at `now`."""
        return self.revoked_at is None and now < self.expires_at

    def allows(self, role: ApiRole) -> bool:
        """Whether its holder may do what needs `role`."""
        return self.role is ApiRole.RESPONDER or self.role is role

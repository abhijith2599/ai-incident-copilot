"""Who is calling and which data they may see. Both come from the token, never from a tool argument."""

import re
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from copilot.engine.telemetry.limits import INCIDENT_ID_PATTERN

JWT_ISSUER: Final = "incident-copilot"
JWT_AUDIENCE: Final = "incident-copilot-mcp"
JWT_ALGORITHM: Final = "EdDSA"
MAX_JWT_LIFETIME: Final = timedelta(hours=1)
LIVE_SCOPE: Final = "live"
SNAPSHOT_PREFIX: Final = "snapshot:"
_INCIDENT_ID = re.compile(INCIDENT_ID_PATTERN)


class Role(StrEnum):
    """What kind of client this is; the policy file says what each role may call."""

    AGENT = "agent"
    EXTERNAL = "external"


def _check_scope(value: str) -> str:
    # fullmatch: `re.match` with `$` would accept a trailing newline, and the id becomes a directory name.
    if value == LIVE_SCOPE or (
        value.startswith(SNAPSHOT_PREFIX) and _INCIDENT_ID.fullmatch(value.removeprefix(SNAPSHOT_PREFIX))
    ):
        return value
    raise ValueError("scope must be 'live' or 'snapshot:<incident id>'")


Scope = Annotated[str, AfterValidator(_check_scope)]
Subject = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]


class Caller(BaseModel):
    """A verified caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: Subject
    role: Role
    scope: Scope
    jti: Subject
    run_id: Subject | None = None

    @property
    def snapshot_id(self) -> str | None:
        """The incident whose snapshot this caller reads, or None for live data."""
        return None if self.scope == LIVE_SCOPE else self.scope.removeprefix(SNAPSHOT_PREFIX)

    @classmethod
    def for_snapshot(cls, incident_id: str, *, subject: str, role: Role, jti: str) -> Self:
        """A caller bound to one snapshot."""
        return cls(subject=subject, role=role, scope=f"{SNAPSHOT_PREFIX}{incident_id}", jti=jti)

"""An incident and the alerts that belong to it."""

from enum import StrEnum
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

FINGERPRINT_PATTERN: Final = r"^[0-9a-f]{16}$"  # as Alertmanager makes it


class IncidentStatus(StrEnum):
    """Only `OPEN` can change, once. There is at most one open incident per service."""

    OPEN = "open"
    RESOLVED = "resolved"  # the shop was measured to work again, with or without an action
    NOT_CONFIRMED = "not_confirmed"  # Prometheus did not know the alert, so there was nothing


class Incident(FrozenModel):
    """One open or closed incident."""

    id: UUID
    service: str  # where the symptom shows, not where the cause is
    status: IncidentStatus
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None  # set by the database together with the status
    last_event: int = Field(ge=0)  # the number of its newest event; 0 before the first


class AlertKey(FrozenModel):
    """What makes a notification a repeated one: the same alert that began at the same time."""

    fingerprint: Annotated[str, StringConstraints(pattern=FINGERPRINT_PATTERN)]
    starts_at: UtcDatetime


class AlertNotice(FrozenModel):
    """One alert of a webhook call, after everything unknown was dropped.

    Untrusted: anybody with the token can send it, so an `ends_at` proves nothing about the shop.
    """

    key: AlertKey
    alert: AlertFacts
    ends_at: UtcDatetime | None = None  # None while it is firing

    @model_validator(mode="after")
    def _times_fit(self) -> Self:
        if self.key.starts_at != self.alert.starts_at:
            raise ValueError("the key and the alert begin at different times")
        if self.ends_at is not None and self.ends_at < self.key.starts_at:
            raise ValueError("an alert cannot end before it starts")
        return self

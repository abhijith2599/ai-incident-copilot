"""The part of Alertmanager's webhook (version 4) that is read; the rest is dropped."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from copilot.engine.telemetry.models import UtcDatetime
from copilot.features.alerts.constants import MAX_ALERTS


class NotifiedAlert(BaseModel):
    """One alert as it was sent. Only its name and service are looked at among the labels."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    status: Literal["firing", "resolved"]
    fingerprint: Annotated[str, StringConstraints(max_length=64)]
    labels: dict[str, str]
    starts_at: UtcDatetime = Field(alias="startsAt")
    ends_at: UtcDatetime = Field(alias="endsAt")  # means something only for a resolved one


class Notification(BaseModel):
    """The body of the webhook."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    alerts: tuple[NotifiedAlert, ...] = Field(max_length=MAX_ALERTS)


class NotificationRead(BaseModel):
    """What became of the alerts, for whoever looks at the webhook by hand."""

    taken: int  # new, ended or known already
    left_out: int  # not ours, or with impossible times

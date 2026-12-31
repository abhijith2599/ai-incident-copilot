"""What happened to an incident, one payload per kind.

The api sends them to clients, so they hold no evidence, no prompt and no text of a model.
"""

from enum import StrEnum
from typing import Annotated, Final, Literal, Protocol
from uuid import UUID

from pydantic import Field, TypeAdapter

from copilot.engine.actions import ActionType, Outcome, Person
from copilot.engine.agent.contracts import AlertFacts, RunStatus
from copilot.engine.incidents.incident import IncidentStatus
from copilot.engine.incidents.jobs import JobEnd, JobTrigger
from copilot.engine.telemetry.health import RouteHealth
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

# `NOTIFY` on this channel carries the id of the incident and nothing else.
EVENT_CHANNEL: Final = "incident_events"


class EventKind(StrEnum):
    """The values of the column `incident_events.kind`."""

    INCIDENT_OPENED = "incident_opened"
    ALERT_JOINED = "alert_joined"
    ALERT_ENDED = "alert_ended"
    RUN_QUEUED = "run_queued"
    RUN_STARTED = "run_started"
    CANCEL_REQUESTED = "cancel_requested"
    RUN_ENDED = "run_ended"
    ACTIONS_PROPOSED = "actions_proposed"
    ACTION_DECIDED = "action_decided"
    ACTION_STARTED = "action_started"
    ACTION_ENDED = "action_ended"
    RECOVERY_CHECKED = "recovery_checked"
    INCIDENT_CLOSED = "incident_closed"


class Recovery(StrEnum):
    """What an action did for the shop."""

    RECOVERED = "recovered"
    NOT_RECOVERED = "not_recovered"
    UNCLEAR = "unclear"  # too little traffic, no Prometheus, or it got better before the action


class IncidentOpened(FrozenModel):
    """By the api (2a), before the first alert joins."""

    kind: Literal[EventKind.INCIDENT_OPENED] = EventKind.INCIDENT_OPENED
    service: str


class AlertJoined(FrozenModel):
    """By the api (2a), for every new alert, the first one included."""

    kind: Literal[EventKind.ALERT_JOINED] = EventKind.ALERT_JOINED
    alert: AlertFacts
    after_action: bool  # began within `AFTER_ACTION` of an action, so it starts no run


class AlertEnded(FrozenModel):
    """By the api (2a): a notification said so. It proves no recovery."""

    kind: Literal[EventKind.ALERT_ENDED] = EventKind.ALERT_ENDED
    name: str
    starts_at: UtcDatetime
    ends_at: UtcDatetime


class RunQueued(FrozenModel):
    """By the api (2a)."""

    kind: Literal[EventKind.RUN_QUEUED] = EventKind.RUN_QUEUED
    job_id: UUID
    trigger: JobTrigger
    requested_by: Person | None
    not_before: UtcDatetime
    expires_at: UtcDatetime


class RunStarted(FrozenModel):
    """By the worker (2a) with the claim. A second attempt is a new run; the first has no event of its end."""

    kind: Literal[EventKind.RUN_STARTED] = EventKind.RUN_STARTED
    job_id: UUID
    attempt: int


class CancelRequested(FrozenModel):
    """By the api (2b)."""

    kind: Literal[EventKind.CANCEL_REQUESTED] = EventKind.CANCEL_REQUESTED
    job_id: UUID
    requested_by: Person


class RunEnded(FrozenModel):
    """By the worker (2a), with the end of the job, also for one that never started."""

    kind: Literal[EventKind.RUN_ENDED] = EventKind.RUN_ENDED
    job_id: UUID
    end: JobEnd
    run_status: RunStatus | None  # None when no run was stored


class ActionsProposed(FrozenModel):
    """By the worker (2a), in the transaction that ends the job."""

    kind: Literal[EventKind.ACTIONS_PROPOSED] = EventKind.ACTIONS_PROPOSED
    action_ids: tuple[UUID, ...]
    recommended: UUID | None
    expires_at: UtcDatetime


class ActionDecided(FrozenModel):
    """By the api (2b)."""

    kind: Literal[EventKind.ACTION_DECIDED] = EventKind.ACTION_DECIDED
    action_id: UUID
    action: ActionType
    approved: bool
    decided_by: Person


class ActionStarted(FrozenModel):
    """By the executor (2d), with the claim and so before anything is done. Not for a refusal."""

    kind: Literal[EventKind.ACTION_STARTED] = EventKind.ACTION_STARTED
    action_id: UUID
    action: ActionType


class ActionEnded(FrozenModel):
    """By the executor (2d), also for a refusal."""

    kind: Literal[EventKind.ACTION_ENDED] = EventKind.ACTION_ENDED
    action_id: UUID
    outcome: Outcome


class RecoveryChecked(FrozenModel):
    """By the executor (2d), once per action that was carried out, when its answer is final."""

    kind: Literal[EventKind.RECOVERY_CHECKED] = EventKind.RECOVERY_CHECKED
    action_id: UUID
    recovery: Recovery
    health: RouteHealth


class IncidentClosed(FrozenModel):
    """By the worker (2a). Its proposals are withdrawn from here on."""

    kind: Literal[EventKind.INCIDENT_CLOSED] = EventKind.INCIDENT_CLOSED
    status: Literal[IncidentStatus.RESOLVED, IncidentStatus.NOT_CONFIRMED]


EventData = Annotated[
    IncidentOpened
    | AlertJoined
    | AlertEnded
    | RunQueued
    | RunStarted
    | CancelRequested
    | RunEnded
    | ActionsProposed
    | ActionDecided
    | ActionStarted
    | ActionEnded
    | RecoveryChecked
    | IncidentClosed,
    Field(discriminator="kind"),
]
# Reads the column `data`, which holds the payload with its kind.
EVENT_DATA: Final[TypeAdapter[EventData]] = TypeAdapter(EventData)


class Event(FrozenModel):
    """A stored event."""

    incident_id: UUID
    number: int = Field(ge=1)  # 1, 2, 3, ... without a gap; the id of the server-sent event
    run_id: UUID | None
    created_at: UtcDatetime
    data: EventData


class EventLog(Protocol):
    """Written by 2b. `append` is used by the api, the worker and the executor, `after` by the api."""

    async def append(self, incident_id: UUID, data: EventData, *, run_id: UUID | None = None) -> int:
        """Store the next event in the open transaction of the caller, notify and return its number.

        It locks the row of the incident until the commit, so a reader never sees a number before a smaller
        one. A closed incident takes events too, such as the outcome of an action.

        Raises:
            IncidentNotFoundError: There is no such incident.
        """
        ...

    async def after(self, incident_id: UUID, number: int, limit: int = 100) -> list[Event]:
        """The events with a greater number, in their order. Empty for an unknown incident, too."""
        ...

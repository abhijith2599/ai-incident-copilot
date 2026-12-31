"""The queue between an alert, or a person who asks, and the worker that runs the agent."""

from collections.abc import Sequence
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Final, Protocol, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from copilot.engine.actions import Person
from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.incidents.incident import AlertKey
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

MAX_ATTEMPTS: Final = 2
END_CODE_PATTERN: Final = r"^[a-z][a-z0-9_.]{0,63}$"
# End codes that `JobQueue.sweep` uses. The worker has more of its own, such as the code of an error.
TOO_LATE: Final = "too_late"
ATTEMPTS_USED_UP: Final = "attempts_used_up"


class JobStatus(StrEnum):
    """Where a job is. `waiting` and `running` are active; an incident has at most one active job.

    waiting -> running | cancelled | skipped
    running -> running (its lease was over; the next attempt) | done | failed | cancelled | skipped
    """

    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"  # the run ended with a report, whatever it says
    FAILED = "failed"  # the run ended without one, or its worker was lost and no other attempt may start
    CANCELLED = "cancelled"  # by a person
    SKIPPED = "skipped"  # no model was asked: too late to start, not confirmed, over the cap


ACTIVE: Final = frozenset({JobStatus.WAITING, JobStatus.RUNNING})


class JobTrigger(StrEnum):
    """Why there is a job. The cooldown is only for alerts, the cap per day for both."""

    ALERT = "alert"
    REQUEST = "request"


class NewJob(FrozenModel):
    """A run that somebody wants."""

    incident_id: UUID
    alert: AlertKey  # of this incident; for a request its newest one
    trigger: JobTrigger
    requested_by: Person | None = None
    not_before: UtcDatetime
    expires_at: UtcDatetime  # not started later than this

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if (self.requested_by is not None) != (self.trigger is JobTrigger.REQUEST):
            raise ValueError("a request, and nothing else, has somebody who made it")
        if self.expires_at <= self.not_before:
            raise ValueError("a job must expire after it may start")
        return self


class Job(FrozenModel):
    """A job as its worker holds it. `run_id` is new for every attempt: the run to start has this id."""

    id: UUID
    incident_id: UUID
    run_id: UUID
    alert: AlertFacts
    trigger: JobTrigger
    attempt: int = Field(ge=1, le=MAX_ATTEMPTS)
    expires_at: UtcDatetime
    lease_owner: str = Field(min_length=1, max_length=64)


class JobEnd(FrozenModel):
    """How a job ends."""

    status: JobStatus
    code: Annotated[str, StringConstraints(pattern=END_CODE_PATTERN)] | None = None  # why

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        if self.status in ACTIVE:
            raise ValueError("this is no end")
        if (self.code is not None) != (self.status in {JobStatus.FAILED, JobStatus.SKIPPED}):
            raise ValueError("a failed or skipped job, and no other, has a code")
        return self


class EndedJob(FrozenModel):
    """A job that `sweep` ended; the caller appends its event."""

    id: UUID
    incident_id: UUID
    run_id: UUID | None  # of its last attempt
    end: JobEnd


def swept_end(status: JobStatus, attempts: int, *, is_cancelled: bool, is_too_late: bool) -> JobEnd | None:
    """The end that `sweep` gives an active job without a live lease; None if it may still be claimed.

    A lost worker may have asked a model already, so its job never ends as skipped.
    """
    if is_cancelled:
        return JobEnd(status=JobStatus.CANCELLED)
    if is_too_late:
        lost = status is JobStatus.RUNNING
        return JobEnd(status=JobStatus.FAILED if lost else JobStatus.SKIPPED, code=TOO_LATE)
    if attempts >= MAX_ATTEMPTS:
        return JobEnd(status=JobStatus.FAILED, code=ATTEMPTS_USED_UP)
    return None


class Lease(StrEnum):
    """What a worker learns when it renews. Compare it: every value is true."""

    HELD = "held"
    CANCEL_REQUESTED = "cancel_requested"  # still held: stop the run, then `finish` as cancelled
    LOST = "lost"  # another worker may have the job: stop and store nothing more


class JobQueue(Protocol):
    """Written by 2a. `enqueue` is used by the api (webhook and request of a run), the rest by the worker.

    Like the stores of `engine.actions`, it works in the open transaction of its caller, which appends the
    events. All times are compared with the clock of the database.
    """

    async def enqueue(self, job: NewJob) -> UUID | None:
        """Store a waiting job and return its id; None when the incident has an active one."""
        ...

    async def sweep(self) -> Sequence[EndedJob]:
        """End what must not run any more; call it before `claim`.

        Every waiting job, and every running one without a live lease, ends as `swept_end` says. Cancelled
        means that `cancel_requested_at` is set, too late that `expires_at` is over.
        """
        ...

    async def claim(self, worker: str, lease: timedelta) -> Job | None:
        """Take the oldest job that may start, or None. Rows locked by others are skipped, never waited for.

        May start: waiting and past `not_before`, or running without a live lease and with attempts left; not
        expired, and no cancel requested. The job gets a new `run_id`, one more attempt and the lease.
        """
        ...

    async def renew(self, job: Job, lease: timedelta) -> Lease:
        """Extend the lease from now. Lost: it was over, or the job has ended or has another `run_id`."""
        ...

    async def finish(self, job: Job, end: JobEnd) -> None:
        """End the job. Before anything else in the transaction that stores what the run gave.

        Raises:
            LeaseLostError: The lease is lost. The transaction must not be committed.
        """
        ...

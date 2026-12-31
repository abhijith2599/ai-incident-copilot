"""Where proposals, decisions and executions are kept.

An implementation gets the open transaction (`AsyncSession`) of its caller in its constructor and never
commits: the change, the event about it and whatever belongs to it are stored together or not at all. The
caller opens it with `core.db.transaction` and appends the event.
"""

from collections.abc import Sequence
from datetime import timedelta
from typing import Annotated, Final, Protocol
from uuid import UUID

from pydantic import StringConstraints

from copilot.engine.actions.action import Option, Proposal, Scan, Sha256
from copilot.engine.actions.shop import ImageId
from copilot.engine.actions.status import Outcome
from copilot.engine.telemetry.health import RouteHealth
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

PROPOSAL_LIFETIME: Final = timedelta(minutes=15)
# After an action: an alert that begins within this time belongs to it, and a shop that still fails then
# has not recovered.
AFTER_ACTION: Final = timedelta(minutes=6)
HEARTBEAT_EVERY: Final = timedelta(seconds=10)
EXECUTOR_IS_OFF_AFTER: Final = timedelta(seconds=30)  # without a heartbeat
PERSON_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"
Person = Annotated[str, StringConstraints(pattern=PERSON_PATTERN)]  # the name of an api token


class NewProposals(FrozenModel):
    """The options of one run, to be stored."""

    incident_id: UUID
    run_id: UUID
    as_of: UtcDatetime
    options: tuple[Option, ...]
    health: RouteHealth
    scan: Scan = Scan()


class DecisionRequest(FrozenModel):
    """What a person sends."""

    action_id: UUID
    approved: bool
    sha256: Sha256  # of the proposal that was shown
    decided_by: Person


class Decision(DecisionRequest):
    """A stored decision."""

    run_id: UUID
    decided_at: UtcDatetime


class Execution(FrozenModel):
    """A stored execution. It is going on while there is no outcome."""

    action_id: UUID
    sha256: Sha256
    started_at: UtcDatetime
    outcome: Outcome | None = None
    finished_at: UtcDatetime | None = None
    image_id: ImageId | None = None


class ProposalStore(Protocol):
    """Written by 2c, used by the worker (2a)."""

    async def propose(self, new: NewProposals) -> tuple[Proposal, ...]:
        """Store one proposal per option, in this order, valid for `PROPOSAL_LIFETIME` from now.

        Call it after `JobQueue.finish` in the same transaction, which proves that the lease is still held.
        The run must have ended with a report.
        """
        ...


class DecisionStore(Protocol):
    """Written by 2b, used by the api."""

    async def decide(self, request: DecisionRequest) -> Decision:
        """Store the decision of a person. Of two at the same time, one wins.

        Raises:
            ActionNotFoundError: There is no such proposal.
            ActionOutdatedError: The hash is another one.
            ActionNotOpenError: Its status is not `OPEN`, or became another one meanwhile.
        """
        ...


class ExecutionStore(Protocol):
    """Written by 2d, used by the executor."""

    async def next_approved(self) -> Proposal | None:
        """The oldest approval that can be claimed: status `APPROVED`, no execution, not `no_action`.

        A proposal that is not `is_intact`, or whose decision has another hash, is left out and logged.
        """
        ...

    async def claim_execution(self, proposal: Proposal) -> bool:
        """Take the right to carry it out. Commit before acting.

        One statement checks approval, hash, expiry, incident and newest run again and inserts the row.
        False if any of them is no longer true, if somebody else was faster, or while another action is
        going on.
        """
        ...

    async def refuse_execution(self, proposal: Proposal, outcome: Outcome) -> bool:
        """Store that nothing was done, with one of `REFUSALS`. False when `claim_execution` would be."""
        ...

    async def finish_execution(
        self, action_id: UUID, outcome: Outcome, *, image_id: str | None = None
    ) -> None:
        """Store the outcome of a claimed action, once.

        Raises:
            ValueError: There is no execution of this action without an outcome.
        """
        ...

    async def close_interrupted(self) -> Sequence[Execution]:
        """Give every execution without an outcome the outcome `UNKNOWN`; return them.

        Only at the start of the executor, while it holds the lock: nobody else can be carrying one out then.
        """
        ...

    async def beat(self) -> None:
        """Tell the api that the executor is there. Every `HEARTBEAT_EVERY`, in a transaction of its own."""
        ...


class ActionStore(ProposalStore, DecisionStore, ExecutionStore, Protocol):
    """The three together. No process has all of them: each database login may write its own part only."""

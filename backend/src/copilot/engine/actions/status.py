"""Where a proposal and an execution are. Only facts are stored; what follows from them is worked out here."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final


class Outcome(StrEnum):
    """How an execution ended. None in the database means that it is still going on."""

    SUCCEEDED = "succeeded"  # the action was carried out; whether the shop recovered is another question
    FAILED = "failed"  # it was tried, and Docker or the network said no
    REFUSED_STALE = (
        "refused_stale"  # nothing done: another commit runs, or the container is newer than the data
    )
    REFUSED_RECOVERED = "refused_recovered"  # nothing done: the shop is healthy already
    REFUSED_IMPOSSIBLE = (
        "refused_impossible"  # nothing done: no such image, service, commit, setting or address
    )
    UNKNOWN = "unknown"  # the executor or the database was lost after the claim; never repeated


REFUSALS: Final = frozenset({Outcome.REFUSED_STALE, Outcome.REFUSED_RECOVERED, Outcome.REFUSED_IMPOSSIBLE})


class ProposalStatus(StrEnum):
    """What can still happen to a proposal. Never stored."""

    OPEN = "open"  # can be decided
    APPROVED = "approved"  # can be claimed, or has an execution
    REJECTED = "rejected"
    NOT_CHOSEN = "not_chosen"  # another option of the run was approved
    WITHDRAWN = "withdrawn"  # the incident is over, or a newer run took its place
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposalFacts:
    """What decides the status, all read in one transaction."""

    expires_at: datetime
    now: datetime  # `clock_timestamp()` of the database, never the clock of the process
    decision: bool | None  # True approved, False rejected, None no decision
    other_approved: bool  # an approval of another option of the same run
    has_execution: bool
    incident_is_open: bool
    is_newest_run: bool  # see the package docstring


def proposal_status(facts: ProposalFacts) -> ProposalStatus:
    """The one rule for the api and the executor.

    A decision can be made only in `OPEN` and an execution claimed only in `APPROVED` without an execution.
    An approval that nobody claimed in time ends as `EXPIRED` or `WITHDRAWN`.
    """
    if facts.has_execution:
        return ProposalStatus.APPROVED
    if facts.decision is False:
        return ProposalStatus.REJECTED
    if facts.other_approved:
        return ProposalStatus.NOT_CHOSEN
    if not facts.incident_is_open or not facts.is_newest_run:
        return ProposalStatus.WITHDRAWN
    if facts.now >= facts.expires_at:
        return ProposalStatus.EXPIRED
    return ProposalStatus.APPROVED if facts.decision else ProposalStatus.OPEN

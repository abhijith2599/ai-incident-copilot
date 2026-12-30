"""What a run ends with. Code builds it from checked parts, so replaying a run gives exactly the same report.

It therefore holds no run id, no time of the run and no latency. Times in it are times of the incident.
"""

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from copilot.engine.agent.diagnosis import Hypothesis, PlainText, RuledOut, WantedCheck
from copilot.engine.agent.evidence import AlertFacts, DroppedEvidence, EvidenceId
from copilot.engine.telemetry.models import TimeWindow, UtcDatetime


class RunStatus(StrEnum):
    """Where a run is. The values of the column `runs.status`."""

    RUNNING = "running"
    DIAGNOSED = "diagnosed"
    NOT_ENOUGH_EVIDENCE = "not_enough_evidence"
    NOT_DIAGNOSED = "not_diagnosed"  # the model's answer was unusable, also after its repair
    DEFERRED = "deferred"  # no model could answer, or the run was interrupted
    FAILED = "failed"


# The ends that have a report. Every other end is an exception for the caller of `run_agent`.
REPORTED: Final = frozenset({RunStatus.DIAGNOSED, RunStatus.NOT_ENOUGH_EVIDENCE, RunStatus.NOT_DIAGNOSED})


STOP_CODE_PATTERN: Final = r"^[a-z][a-z0-9_.]{0,63}$"
INTERRUPTED: Final = "interrupted"
ABANDONED: Final = "abandoned"  # its process ended without storing an end


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RunStop(_Frozen):
    """Why a run ended without a report."""

    # A `DeferReason`, the code of an `AppError`, INTERRUPTED or ABANDONED. Never the text of an error.
    code: str = Field(pattern=STOP_CODE_PATTERN)
    retry_at: UtcDatetime | None = None  # when a limit is free again; only for `deferred`


class Impact(_Frozen):
    """The alerted metric now against before."""

    metric: str
    unit: str
    before: float
    now: float  # the last sample
    now_at: UtcDatetime
    began_at: UtcDatetime | None  # None: no clear change was found
    is_ongoing: bool
    evidence_id: EvidenceId


class EvidenceLine(_Frozen):
    """One cited piece of evidence in a line for a human."""

    evidence_id: EvidenceId
    text: PlainText


class ReportedDeploy(BaseModel):
    """A deploy, whoever caused the incident."""

    model_config = ConfigDict(frozen=True, extra="ignore")  # built from the answer of the tool

    service: PlainText
    commit: PlainText
    deployed_at: UtcDatetime
    message: PlainText  # as its author wrote it


class ProcessStarts(_Frozen):
    """When a service started since shortly before the alert, whatever the reason."""

    service: PlainText
    started_at: tuple[UtcDatetime, ...]
    not_listed: int  # starts of the whole answer that the tool left out


class RejectedCheck(_Frozen):
    """A check the model asked for and code did not make."""

    check: WantedCheck
    reason: PlainText


class RunReport(_Frozen):
    """The result of a run that was not deferred.

    `hypotheses` cite evidence that was shown to the model; they are not proven. An empty tuple comes with
    `not_enough_evidence`, or with the status `not_diagnosed`.
    """

    status: RunStatus
    alert: AlertFacts
    impact: Impact | None
    # When the errors of the first hypothesis' component began that still went on after the alert. It dates
    # the cause better than the impact, which a harmless restart can begin earlier.
    first_failure_at: UtcDatetime | None
    hypotheses: tuple[Hypothesis, ...]
    not_enough_evidence: PlainText | None
    # Why this is what the model said before the checks it wanted: the code of an error; None if it is not.
    second_round_problem: str | None
    citations_dropped: int  # they were real, but said nothing about their subject
    evidence: tuple[EvidenceLine, ...]
    ruled_out: tuple[RuledOut, ...]
    deploys: tuple[ReportedDeploy, ...]  # newest first
    deploys_not_listed: int  # older ones that the tool left out
    deploys_asked: TimeWindow | None
    deploys_covered: TimeWindow | None  # the time really searched for deploys; None if that is unknown
    process_starts: tuple[ProcessStarts, ...]  # of services that had any
    not_looked_at: tuple[PlainText, ...]  # services that nobody asked about, for lack of room
    unavailable: tuple[PlainText, ...]  # questions that nobody could answer
    dropped: tuple[DroppedEvidence, ...]  # not shown to the model for this diagnosis, for lack of room
    rejected_checks: tuple[RejectedCheck, ...]
    next_check: PlainText | None  # for a human

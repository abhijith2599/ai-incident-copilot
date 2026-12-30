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


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RunStop(_Frozen):
    """Why a run ended without a report."""

    # A `DeferReason`, the code of an `AppError`, or INTERRUPTED. Never the text of an error.
    code: str = Field(pattern=STOP_CODE_PATTERN)
    retry_at: UtcDatetime | None = None  # when a limit is free again; only for `deferred`


class Impact(_Frozen):
    """The alerted metric now against before."""

    metric: str
    unit: str
    before: float
    now: float
    began_at: UtcDatetime | None  # None: no clear start was found
    is_ongoing: bool
    evidence_id: EvidenceId


class EvidenceLine(_Frozen):
    """One cited piece of evidence in a line for a human."""

    evidence_id: EvidenceId
    text: PlainText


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
    hypotheses: tuple[Hypothesis, ...]
    not_enough_evidence: PlainText | None
    evidence: tuple[EvidenceLine, ...]
    ruled_out: tuple[RuledOut, ...]
    deploys_covered: TimeWindow | None  # the time really searched for deploys; None if that is unknown
    unavailable: tuple[PlainText, ...]  # questions that nobody could answer
    dropped: tuple[DroppedEvidence, ...]  # not shown to the model in its last call, for lack of room
    rejected_checks: tuple[RejectedCheck, ...]
    next_check: PlainText | None  # for a human

"""What the api says about incidents.

Texts of models, logs, commits and alerts are untrusted. They are plain strings without control characters
and must be shown as plain text: no links, no markup.
"""

from uuid import UUID

from pydantic import BaseModel, Field

from copilot.engine.actions import (
    Action,
    Decision,
    Execution,
    ProposalStatus,
    Release,
    Scan,
)
from copilot.engine.agent.contracts import (
    DroppedEvidence,
    EvidenceLine,
    Hypothesis,
    Impact,
    ProcessStarts,
    RejectedCheck,
    ReportedDeploy,
    RuledOut,
    RunStatus,
)
from copilot.engine.incidents import IncidentStatus, JobStatus, JobTrigger, Recovery
from copilot.engine.telemetry.health import RouteHealth
from copilot.engine.telemetry.models import TimeWindow, UtcDatetime


class IncidentSummary(BaseModel):
    """One line of the list."""

    id: UUID
    service: str
    status: IncidentStatus
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None
    last_event: int


class AlertView(BaseModel):
    """An alert of the incident."""

    name: str
    symptom: str
    severity: str
    starts_at: UtcDatetime
    ends_at: UtcDatetime | None
    received_at: UtcDatetime
    after_action: bool


class RunView(BaseModel):
    """A job and the run of its last attempt."""

    job_id: UUID
    trigger: JobTrigger
    requested_by: str | None
    job_status: JobStatus
    end_code: str | None
    attempts: int
    created_at: UtcDatetime
    cancel_requested_at: UtcDatetime | None
    run_id: UUID | None
    run_status: RunStatus | None = Field(description="None until the agent has stored the run.")
    stop_code: str | None
    retry_at: UtcDatetime | None
    is_newest: bool = Field(description="Only the actions of this run can be approved.")


class Findings(BaseModel):
    """What code measured and collected in a run. Deploy messages and evidence lines are untrusted."""

    impact: Impact | None
    first_failure_at: UtcDatetime | None
    evidence: tuple[EvidenceLine, ...] = Field(description="Untrusted text from logs and other telemetry.")
    deploys: tuple[ReportedDeploy, ...] = Field(description="Their messages are as the authors wrote them.")
    deploys_not_listed: int
    deploys_asked: TimeWindow | None
    deploys_covered: TimeWindow | None
    process_starts: tuple[ProcessStarts, ...]
    not_looked_at: tuple[str, ...]
    unavailable: tuple[str, ...]
    dropped: tuple[DroppedEvidence, ...]
    citations_dropped: int
    second_round_problem: str | None
    next_check: str | None


class ModelOpinion(BaseModel):
    """What the model said. Untrusted and not proven: it can repeat whatever a log told it."""

    hypotheses: tuple[Hypothesis, ...] = Field(
        description="The first is its best guess, the next its second."
    )
    ruled_out: tuple[RuledOut, ...]
    not_enough_evidence: str | None
    rejected_checks: tuple[RejectedCheck, ...]


class ReportView(BaseModel):
    """The report of the newest run."""

    run_id: UUID
    status: RunStatus
    findings: Findings
    model_opinion: ModelOpinion


class WrittenByCode(BaseModel):
    """What a person must see before deciding. Every value comes from the shop, none from a model."""

    action: Action
    interrupts_service: bool = Field(description="The service is made anew, so it is away for a moment.")
    later_releases: tuple[Release, ...] = Field(description="Newer releases that a rollback also undoes.")
    restored_value: str | None = Field(description="The default that a setting goes back to.")
    health_at_proposal: RouteHealth
    data_ends_at: UtcDatetime
    expires_at: UtcDatetime


class RecoveryView(BaseModel):
    """Whether the shop recovered after an action."""

    recovery: Recovery
    health: RouteHealth
    checked_at: UtcDatetime


class ActionView(BaseModel):
    """An offered action and what became of it."""

    id: UUID
    run_id: UUID
    sha256: str = Field(description="Send it back with the decision: it says what was shown.")
    status: ProposalStatus = Field(description="Computed for the moment of this answer.")
    is_recommended: bool
    is_intact: bool = Field(description="False: the stored action was altered and cannot be approved.")
    written_by_code: WrittenByCode
    injection_scan: Scan = Field(description="A mark only. A clean one is no proof.")
    decision: Decision | None
    execution: Execution | None
    recovery: RecoveryView | None


class ExecutorView(BaseModel):
    """Whether anything would carry out an approved action."""

    is_on: bool
    last_seen: UtcDatetime | None


class IncidentDetail(BaseModel):
    """Everything about one incident. The newest alerts, runs and actions, up to a fixed number each."""

    incident: IncidentSummary
    executor: ExecutorView
    actions: list[ActionView] = Field(description="Newest run first; within a run as offered.")
    report: ReportView | None = Field(description="Of the newest run; None before it has one.")
    runs: list[RunView] = Field(description="Newest first.")
    alerts: list[AlertView] = Field(description="Newest first.")


class RunRequested(BaseModel):
    """The job that will run the agent."""

    job_id: UUID


class CancelAccepted(BaseModel):
    """The worker stops the run when it next looks."""

    job_id: UUID
    incident_id: UUID

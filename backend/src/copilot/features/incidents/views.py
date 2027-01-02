"""From rows to what the api says. Pure."""

from collections.abc import Sequence
from uuid import UUID

from copilot.engine.actions import ActionType, proposal_status
from copilot.engine.actions.models import ActionDecisionRow, ActionExecutionRow, ActionProposalRow
from copilot.engine.actions.rows import (
    IncidentMoment,
    decision_of,
    execution_of,
    facts_of,
    proposal_of,
)
from copilot.engine.agent.contracts import RunReport
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import EVENT_DATA, RecoveryChecked
from copilot.engine.incidents.models import IncidentAlertRow, IncidentEventRow, IncidentRow, RunJobRow
from copilot.features.incidents.schemas import (
    ActionView,
    AlertView,
    Findings,
    IncidentSummary,
    ModelOpinion,
    RecoveryView,
    ReportView,
    RunView,
    WrittenByCode,
)

# These make the service anew.
_INTERRUPTING = frozenset(
    {ActionType.ROLLBACK_SERVICE, ActionType.RESTORE_SETTING, ActionType.RESTART_SERVICE}
)


def summary_of(row: IncidentRow) -> IncidentSummary:
    """One incident."""
    return IncidentSummary.model_validate(row, from_attributes=True)


def alert_of(row: IncidentAlertRow) -> AlertView:
    """One alert."""
    return AlertView.model_validate(row, from_attributes=True)


def run_of(job: RunJobRow, run: Run | None, newest: UUID | None) -> RunView:
    """One job and its run."""
    return RunView(
        job_id=job.id,
        trigger=job.trigger,
        requested_by=job.requested_by,
        job_status=job.status,
        end_code=job.end_code,
        attempts=job.attempts,
        created_at=job.created_at,
        cancel_requested_at=job.cancel_requested_at,
        run_id=job.run_id,
        run_status=None if run is None else run.status,
        stop_code=None if run is None else run.stop_code,
        retry_at=None if run is None else run.retry_at,
        is_newest=job.run_id is not None and job.run_id == newest,
    )


def report_of(run_id: UUID, stored: object) -> ReportView:
    """The stored report, split into what code found and what the model said.

    Reading it through `RunReport` again strips control and direction characters, whatever wrote the row.
    """
    report = RunReport.model_validate(stored)
    fields = report.model_dump()
    return ReportView(
        run_id=run_id,
        status=report.status,
        findings=Findings.model_validate({name: fields[name] for name in Findings.model_fields}),
        model_opinion=ModelOpinion.model_validate({name: fields[name] for name in ModelOpinion.model_fields}),
    )


def recoveries_of(events: Sequence[IncidentEventRow]) -> dict[UUID, RecoveryView]:
    """The recovery of each action that has one."""
    found = {}
    for row in events:
        data = EVENT_DATA.validate_python(row.data)
        if isinstance(data, RecoveryChecked):
            found[data.action_id] = RecoveryView(
                recovery=data.recovery, health=data.health, checked_at=row.created_at
            )
    return found


def actions_of(
    proposals: Sequence[ActionProposalRow],
    moment: IncidentMoment,
    decisions: Sequence[ActionDecisionRow],
    executions: Sequence[ActionExecutionRow],
    recoveries: dict[UUID, RecoveryView],
) -> list[ActionView]:
    """Every offered action with its status at `moment`."""
    decided = {row.action_id: decision_of(row) for row in decisions}
    executed = {row.action_id: execution_of(row) for row in executions}
    views = []
    for row in proposals:
        proposal = proposal_of(row)
        shown = WrittenByCode(
            action=proposal.action,
            interrupts_service=proposal.action.type in _INTERRUPTING,
            later_releases=proposal.later_releases,
            restored_value=proposal.restored_value,
            health_at_proposal=proposal.health,
            data_ends_at=proposal.as_of,
            expires_at=proposal.expires_at,
        )
        status = proposal_status(facts_of(row, moment, decisions, frozenset(executed)))
        views.append(
            ActionView(
                id=proposal.id,
                run_id=proposal.run_id,
                sha256=proposal.sha256,
                status=status,
                is_recommended=proposal.recommended,
                is_intact=proposal.is_intact,
                written_by_code=shown,
                injection_scan=proposal.scan,
                decision=decided.get(row.id),
                execution=executed.get(row.id),
                recovery=recoveries.get(row.id),
            )
        )
    return views

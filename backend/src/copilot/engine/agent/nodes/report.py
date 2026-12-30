"""`report`: puts the result together, without a model."""

from collections.abc import Iterator, Sequence
from datetime import datetime

from copilot.engine.agent.compression.answers import DeploysView, ErrorsView, RestartsView
from copilot.engine.agent.compression.blocks import Answer
from copilot.engine.agent.compression.scene import baseline_end, is_active
from copilot.engine.agent.compression.text import question
from copilot.engine.agent.contracts import (
    AlertFacts,
    Diagnosis,
    Evidence,
    ProcessStarts,
    ReportedDeploy,
    RunReport,
    RunStatus,
    ToolFailure,
)
from copilot.engine.agent.evidence_lines import cited_lines
from copilot.engine.agent.impact import impact_of
from copilot.engine.agent.next_check import next_check
from copilot.engine.agent.overview import answers_of
from copilot.engine.agent.state import RunState, StateUpdate
from copilot.engine.telemetry.models import TimeWindow

type Results = Sequence[Evidence | ToolFailure]


async def report(state: RunState) -> StateUpdate:
    """The last step."""
    return {"report": build_report(state)}


def build_report(state: RunState) -> RunReport:
    """The checked diagnosis together with what code can tell on its own."""
    run, results = state["request"], state["results"]
    diagnosis, compressed = state["diagnosis"], state["compressed"]
    searched = next(iter(answers_of(results, DeploysView)), None)
    deploys = searched.view.deploys if searched else ()
    return RunReport(
        status=_status(diagnosis),
        alert=run.alert,
        impact=impact_of(run.alert, results),
        first_failure_at=_first_failure(diagnosis, results, run.alert),
        hypotheses=diagnosis.hypotheses if diagnosis else (),
        not_enough_evidence=diagnosis.not_enough_evidence if diagnosis else None,
        second_round_problem=state["second_round_problem"],
        citations_dropped=state["citations_dropped"],
        evidence=tuple(cited_lines(diagnosis, compressed, results, run.alert)),
        ruled_out=diagnosis.ruled_out if diagnosis else (),
        deploys=tuple(ReportedDeploy.model_validate(dict(deploy)) for deploy in deploys),
        deploys_not_listed=searched.view.omitted if searched else 0,
        deploys_asked=_asked_window(searched) if searched else None,
        deploys_covered=TimeWindow(**dict(searched.view.window)) if searched else None,
        process_starts=tuple(_process_starts(results, run.alert)),
        not_looked_at=state["skipped"],
        unavailable=(*_unanswered(results, run.alert), *_never_asked(state)),
        dropped=compressed.dropped if compressed else (),
        rejected_checks=tuple(state["rejected"]),
        next_check=next_check(run.alert, diagnosis, deploys if searched else None),
    )


def _status(diagnosis: Diagnosis | None) -> RunStatus:
    if diagnosis is None:
        return RunStatus.NOT_DIAGNOSED
    return RunStatus.DIAGNOSED if diagnosis.hypotheses else RunStatus.NOT_ENOUGH_EVIDENCE


def _first_failure(diagnosis: Diagnosis | None, results: Results, alert: AlertFacts) -> datetime | None:
    if diagnosis is None or not diagnosis.hypotheses:
        return None
    component = diagnosis.hypotheses[0].component
    answers = [answer for answer in answers_of(results, ErrorsView) if answer.service == component]
    active = [
        group for answer in answers for group in answer.view.groups if is_active(group, alert.starts_at)
    ]
    return min((group.first_seen for group in active), default=None)


def _unanswered(results: Results, alert: AlertFacts) -> Iterator[str]:
    for item in results:
        if isinstance(item, ToolFailure):
            yield f"{question(item.request, alert.starts_at)} ({item.code.value})"
        elif item.status == "unavailable":
            yield f"{question(item.request, alert.starts_at)} (no data)"


def _never_asked(state: RunState) -> Iterator[str]:
    """Checks that were granted, but the round ended before their answers were there."""
    for request in state["planned"]:
        yield f"{question(request, state['request'].alert.starts_at)} (round not finished)"


def _asked_window(answer: Answer[DeploysView]) -> TimeWindow:
    start, end = answer.asked_window
    return TimeWindow(start=start, end=end)


def _process_starts(results: Results, alert: AlertFacts) -> Iterator[ProcessStarts]:
    seen: set[str] = set()
    for answer in answers_of(results, RestartsView):
        view, service = answer.view, answer.service
        if service is None or service in seen:  # the planned answer comes first
            continue
        seen.add(service)
        recent = tuple(at for at in view.process_starts or () if at >= baseline_end(alert))
        if recent:
            missing = max((view.process_starts_total or 0) - len(view.process_starts or ()), 0)
            yield ProcessStarts(service=service, started_at=recent, not_listed=missing)

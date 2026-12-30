"""`report`: puts the result together, without a model."""

from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Final

from copilot.engine.agent.compression.answers import DeploysView, ErrorsView
from copilot.engine.agent.compression.scene import is_active
from copilot.engine.agent.compression.text import question
from copilot.engine.agent.contracts import (
    AlertFacts,
    Compressed,
    Diagnosis,
    Evidence,
    EvidenceLine,
    ReportedDeploy,
    RunReport,
    RunStatus,
    ToolFailure,
)
from copilot.engine.agent.impact import impact_of
from copilot.engine.agent.next_check import next_check
from copilot.engine.agent.overview import answers_of
from copilot.engine.agent.state import RunState, StateUpdate
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry.models import TimeWindow

_MAX_LINE_CHARS: Final = 400
type Results = Sequence[Evidence | ToolFailure]


async def report(state: RunState) -> StateUpdate:
    """Report the checked diagnosis together with what code can tell on its own."""
    run, results = state["request"], state["results"]
    diagnosis, compressed = state["diagnosis"], state["compressed"]
    searched = next(iter(answers_of(results, DeploysView)), None)
    deploys = searched.view.deploys if searched else ()
    result = RunReport(
        status=_status(diagnosis),
        alert=run.alert,
        impact=impact_of(run.alert, results),
        first_failure_at=_first_failure(diagnosis, results, run.alert),
        hypotheses=diagnosis.hypotheses if diagnosis else (),
        not_enough_evidence=diagnosis.not_enough_evidence if diagnosis else None,
        second_round_failed=state["second_round_failed"],
        evidence=tuple(_cited(diagnosis, compressed, results, run.alert)),
        ruled_out=diagnosis.ruled_out if diagnosis else (),
        deploys=tuple(ReportedDeploy.model_validate(dict(deploy)) for deploy in deploys),
        deploys_not_listed=searched.view.omitted if searched else 0,
        deploys_covered=TimeWindow(**dict(searched.view.window)) if searched else None,
        not_looked_at=state["skipped"],
        unavailable=tuple(_unanswered(results, run.alert)),
        dropped=compressed.dropped if compressed else (),
        rejected_checks=tuple(state["rejected"]),
        next_check=next_check(run.alert, diagnosis, deploys if searched else None),
    )
    return {"report": result}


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


def _cited(
    diagnosis: Diagnosis | None, compressed: Compressed | None, results: Results, alert: AlertFacts
) -> Iterator[EvidenceLine]:
    """One line per cited id, in the order of the citations, about what it was cited for."""
    if diagnosis is None or compressed is None:
        return
    shown = {item.evidence_id: item.excerpts for item in compressed.shown}
    asked = {item.evidence_id: item.request for item in results if isinstance(item, Evidence)}
    seen: set[str] = set()
    for evidence_id, subjects in _citations(diagnosis):
        if evidence_id in seen:
            continue
        seen.add(evidence_id)
        request = asked[evidence_id]
        line = _most_about(subjects, shown[evidence_id], longest=request.tool is ToolName.DIFF)
        words = question(request, alert.starts_at)
        text = line if line.startswith(words) else f"{words}: {line}"
        yield EvidenceLine(evidence_id=evidence_id, text=_cut(text))


def _citations(diagnosis: Diagnosis) -> Iterator[tuple[str, tuple[str, ...]]]:
    for hypothesis in diagnosis.hypotheses:
        subjects = (hypothesis.target or hypothesis.component, hypothesis.component)
        yield from ((evidence_id, subjects) for evidence_id in hypothesis.evidence_ids)
    for ruled_out in diagnosis.ruled_out:
        yield from ((evidence_id, (ruled_out.subject,)) for evidence_id in ruled_out.evidence_ids)


def _most_about(subjects: tuple[str, ...], lines: Sequence[str], *, longest: bool) -> str:
    """The first line that names the first subject, else the second, else the first line of all.

    A change often begins with its imports, so of a diff the longest part tells more than the first.
    """
    for subject in subjects:
        for line in lines:
            if subject in line:
                return line.strip()
    fallback = max(lines, key=len) if longest else lines[0]
    return fallback.strip()


def _cut(text: str) -> str:
    return text if len(text) <= _MAX_LINE_CHARS else f"{text[: _MAX_LINE_CHARS - 3]}..."


def _unanswered(results: Results, alert: AlertFacts) -> Iterator[str]:
    for item in results:
        if isinstance(item, ToolFailure):
            yield f"{question(item.request, alert.starts_at)} ({item.code.value})"
        elif item.status == "unavailable":
            yield f"{question(item.request, alert.starts_at)} (no data)"

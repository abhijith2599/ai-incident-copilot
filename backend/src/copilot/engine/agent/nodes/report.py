"""`report`: puts the result together, without a model."""

from collections.abc import Iterator

from copilot.engine.agent.contracts import (
    Diagnosis,
    Evidence,
    EvidenceLine,
    RunReport,
    RunStatus,
    ToolFailure,
)
from copilot.engine.agent.state import RunState, StateUpdate


async def report(state: RunState) -> StateUpdate:
    """Report the checked diagnosis. Impact, deploy window and next check are still missing."""
    diagnosis, compressed = state["diagnosis"], state["compressed"]
    result = RunReport(
        status=_status(diagnosis),
        alert=state["request"].alert,
        impact=None,
        hypotheses=diagnosis.hypotheses if diagnosis else (),
        not_enough_evidence=diagnosis.not_enough_evidence if diagnosis else None,
        evidence=tuple(_cited(state["results"], diagnosis)) if diagnosis else (),
        ruled_out=diagnosis.ruled_out if diagnosis else (),
        deploys_covered=None,
        unavailable=tuple(_unanswered(state["results"])),
        dropped=compressed.dropped if compressed else (),
        rejected_checks=tuple(state["rejected"]),
        next_check=None,
    )
    return {"report": result}


def _status(diagnosis: Diagnosis | None) -> RunStatus:
    if diagnosis is None:
        return RunStatus.NOT_DIAGNOSED
    return RunStatus.DIAGNOSED if diagnosis.hypotheses else RunStatus.NOT_ENOUGH_EVIDENCE


def _cited(results: list[Evidence | ToolFailure], diagnosis: Diagnosis) -> Iterator[EvidenceLine]:
    cited = {name for hypothesis in diagnosis.hypotheses for name in hypothesis.evidence_ids}
    cited |= {name for ruled_out in diagnosis.ruled_out for name in ruled_out.evidence_ids}
    for item in results:
        if isinstance(item, Evidence) and item.evidence_id in cited:
            cited.remove(item.evidence_id)
            yield EvidenceLine(evidence_id=item.evidence_id, text=_question(item))


def _unanswered(results: list[Evidence | ToolFailure]) -> Iterator[str]:
    for item in results:
        if isinstance(item, ToolFailure) or item.status == "unavailable":
            yield _question(item)


def _question(item: Evidence | ToolFailure) -> str:
    return " ".join([item.request.tool.value, *(str(value) for value in item.request.arguments.values())])

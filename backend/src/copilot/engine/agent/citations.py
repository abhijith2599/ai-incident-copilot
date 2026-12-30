"""Checks what the model cites. A citation shows where a claim comes from, not that it is true."""

from collections.abc import Callable, Iterable, Mapping

from copilot.engine.agent.contracts import (
    Compressed,
    Connection,
    Diagnosis,
    Hypothesis,
    RuledOut,
    ShownEvidence,
)

type Shown = Mapping[str, ShownEvidence]


def citation_problems(diagnosis: Diagnosis, compressed: Compressed) -> list[str]:
    """What is wrong with the citations of a diagnosis, in words for the model; empty if nothing."""
    shown = {item.evidence_id: item for item in compressed.shown}
    problems: list[str] = []
    for number, hypothesis in enumerate(diagnosis.hypotheses, start=1):
        found = _hypothesis_problems(hypothesis, shown)
        problems += [f"hypothesis {number}: {problem}" for problem in found]
    for number, ruled_out in enumerate(diagnosis.ruled_out, start=1):
        found = _ruled_out_problems(ruled_out, shown)
        problems += [f"ruled_out {number}: {problem}" for problem in found]
    return problems


def _hypothesis_problems(hypothesis: Hypothesis, shown: Shown) -> list[str]:
    component, target = hypothesis.component, hypothesis.target
    if not any(component in item.services for item in shown.values()):
        return [f"component {component!r} is no service in the evidence"]
    connection = None if target is None else Connection(service=component, address=target)
    if connection and not any(connection in item.connections for item in shown.values()):
        return [f"target {target!r} is no address that {component!r} calls in the evidence"]
    return _uncited(
        hypothesis.evidence_ids,
        shown,
        lambda item: component in item.services or connection in item.connections,
        target or component,
    )


def _ruled_out_problems(ruled_out: RuledOut, shown: Shown) -> list[str]:
    subject = ruled_out.subject
    return _uncited(
        ruled_out.evidence_ids,
        shown,
        lambda item: (
            subject in item.services
            or subject in item.commits
            or any(subject == connection.address for connection in item.connections)
        ),
        subject,
    )


def _uncited(
    cited: Iterable[str], shown: Shown, concerns: Callable[[ShownEvidence], bool], subject: str
) -> list[str]:
    problems: list[str] = []
    for evidence_id in cited:
        if evidence_id not in shown:
            problems.append(f"{evidence_id!r} is not an evidence id you were shown")
        elif not concerns(shown[evidence_id]):
            problems.append(f"{evidence_id!r} shows nothing about {subject!r}")
    return problems

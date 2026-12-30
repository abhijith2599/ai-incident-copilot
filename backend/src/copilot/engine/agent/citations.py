"""Checks what the model cites. A citation shows where a claim comes from, not that it is true."""

from collections.abc import Iterable

from copilot.engine.agent.contracts import Compressed, Diagnosis


def citation_problems(diagnosis: Diagnosis, compressed: Compressed) -> list[str]:
    """What is wrong with the citations of a diagnosis, in words for the model; empty if nothing."""
    subjects = {item.evidence_id: item.subjects for item in compressed.shown}
    problems: list[str] = []
    for number, hypothesis in enumerate(diagnosis.hypotheses, start=1):
        about = {hypothesis.component, hypothesis.target} - {None}
        problems += _problems(f"hypothesis {number}", about, hypothesis.evidence_ids, subjects)
    for number, item in enumerate(diagnosis.ruled_out, start=1):
        problems += _problems(f"ruled_out {number}", {item.subject}, item.evidence_ids, subjects)
    return problems


def _problems(
    where: str, about: Iterable[str | None], cited: Iterable[str], subjects: dict[str, frozenset[str]]
) -> list[str]:
    known = frozenset[str]().union(*subjects.values())
    problems = [f"{where}: {name!r} does not occur in the evidence" for name in about if name not in known]
    for evidence_id in cited:
        if evidence_id not in subjects:
            problems.append(f"{where}: {evidence_id!r} is not an evidence id you were shown")
        elif subjects[evidence_id].isdisjoint(about):
            problems.append(f"{where}: {evidence_id!r} is about something else")
    return problems

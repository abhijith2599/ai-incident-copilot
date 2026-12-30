"""Checks what the model cites. A citation shows where a claim comes from, not that it is true.

An id that was never shown is made up or was planted in a log, so the answer is refused. A real id that says
nothing about its subject is only careless: it is left out as long as a fitting one remains.
"""

from collections.abc import Iterable, Mapping
from typing import Final, NamedTuple

from copilot.engine.agent.contracts import (
    Compressed,
    Connection,
    Diagnosis,
    Hypothesis,
    RuledOut,
    ShownEvidence,
)

_MAX_CALLERS: Final = 5
type Shown = Mapping[str, ShownEvidence]


class Cleaned(NamedTuple):
    """A valid diagnosis without its careless citations."""

    diagnosis: Diagnosis
    dropped: int  # citations that were left out


def citation_problems(diagnosis: Diagnosis, compressed: Compressed) -> list[str]:
    """Why the diagnosis cannot be used, in words for the model; empty if it can."""
    shown = {item.evidence_id: item for item in compressed.shown}
    problems: list[str] = []
    for number, hypothesis in enumerate(diagnosis.hypotheses, start=1):
        found = _unknown_ids(hypothesis.evidence_ids, shown) or _hypothesis_problems(hypothesis, shown)
        problems += [f"hypothesis {number}: {problem}" for problem in found]
    for number, ruled_out in enumerate(diagnosis.ruled_out, start=1):
        problems += [f"ruled_out {number}: {it}" for it in _unknown_ids(ruled_out.evidence_ids, shown)]
    return problems


def without_careless_citations(diagnosis: Diagnosis, compressed: Compressed) -> Cleaned:
    """Drop ids that say nothing about their subject, and what is ruled out without any that does.

    `diagnosis` must have no `citation_problems`, so every hypothesis keeps at least one id.
    """
    shown = {item.evidence_id: item for item in compressed.shown}
    hypotheses = tuple(
        item.model_copy(update={"evidence_ids": _fitting(item, shown)}) for item in diagnosis.hypotheses
    )
    checked = [
        item.model_copy(update={"evidence_ids": _fitting(item, shown)}) for item in diagnosis.ruled_out
    ]
    changes = {
        "hypotheses": hypotheses,
        "ruled_out": tuple(item for item in checked if item.evidence_ids),
        # It explains an empty list; next to a hypothesis it would only contradict it.
        "not_enough_evidence": None if hypotheses else diagnosis.not_enough_evidence,
    }
    cleaned = diagnosis.model_copy(update=changes)
    return Cleaned(cleaned, _count(diagnosis) - _count(cleaned))


def _hypothesis_problems(hypothesis: Hypothesis, shown: Shown) -> list[str]:
    component, target = hypothesis.component, hypothesis.target
    if not any(component in item.services for item in shown.values()):
        return [f"component {component!r} is {_what_it_is(component, shown)}"]
    connection = Connection(service=component, address=target) if target is not None else None
    if connection and not any(connection in item.connections for item in shown.values()):
        problem = f"target {target!r} is no address that {component!r} calls in the evidence"
        callers = _callers(connection.address, shown)
        return [f"{problem}; that address is called by {callers}" if callers else problem]
    if not _fitting(hypothesis, shown):
        cited = ", ".join(repr(evidence_id) for evidence_id in hypothesis.evidence_ids)
        return [f"{cited} shows nothing about {target or component!r}"]
    return []


def _what_it_is(component: str, shown: Shown) -> str:
    """Models mix up the two ends of a connection, so the answer says where the address belongs."""
    callers = _callers(component, shown)
    if not callers:
        return "no service in the evidence"
    return (
        "known here only as an address. For a fault on that connection, the component is a caller and the "
        f"target this address. Callers: {callers}"
    )


def _callers(address: str, shown: Shown) -> str:
    found = {it.service for item in shown.values() for it in item.connections if it.address == address}
    named = ", ".join(repr(service) for service in sorted(found)[:_MAX_CALLERS])
    more = len(found) - _MAX_CALLERS
    return f"{named} and {more} more" if more > 0 else named


def _unknown_ids(cited: Iterable[str], shown: Shown) -> list[str]:
    return [f"{name!r} is not an evidence id you were shown" for name in cited if name not in shown]


def _fitting(item: Hypothesis | RuledOut, shown: Shown) -> tuple[str, ...]:
    """The cited ids whose evidence concerns what they are cited for."""
    return tuple(name for name in item.evidence_ids if _concerns(shown[name], item))


def _concerns(evidence: ShownEvidence, item: Hypothesis | RuledOut) -> bool:
    if isinstance(item, Hypothesis):
        own = {it.address for it in evidence.connections if it.service == item.component}
        return item.component in evidence.services or item.target in own
    addresses = {connection.address for connection in evidence.connections}
    return item.subject in evidence.services | evidence.commits | addresses


def _count(diagnosis: Diagnosis) -> int:
    cited = [item.evidence_ids for item in diagnosis.hypotheses]
    cited += [item.evidence_ids for item in diagnosis.ruled_out]
    return sum(map(len, cited))

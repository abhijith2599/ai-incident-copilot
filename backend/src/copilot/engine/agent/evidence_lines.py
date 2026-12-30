"""One line for a person about every piece of evidence that a diagnosis cites."""

import re
from collections.abc import Iterator, Sequence
from typing import Final

from copilot.engine.agent.compression.text import question
from copilot.engine.agent.contracts import (
    AlertFacts,
    Compressed,
    Diagnosis,
    Evidence,
    EvidenceLine,
    ToolFailure,
)
from copilot.engine.mcp_server.contracts import ToolName

_MAX_LINE_CHARS: Final = 400


def cited_lines(
    diagnosis: Diagnosis | None,
    compressed: Compressed | None,
    results: Sequence[Evidence | ToolFailure],
    alert: AlertFacts,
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
        # As a whole name: `users` is not named by "users-db:5432".
        name = re.compile(rf"(?<![\w.-]){re.escape(subject)}(?![\w.-])")
        for line in lines:
            if name.search(line):
                return line.strip()
    fallback = max(lines, key=len) if longest else lines[0]
    return fallback.strip()


def _cut(text: str) -> str:
    return text if len(text) <= _MAX_LINE_CHARS else f"{text[: _MAX_LINE_CHARS - 3]}..."

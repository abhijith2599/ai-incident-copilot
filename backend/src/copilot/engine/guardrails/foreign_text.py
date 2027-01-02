"""The texts of the evidence that somebody outside could have written."""

from collections.abc import Iterator, Sequence
from typing import Final

from copilot.engine.agent.compression import read_answer
from copilot.engine.agent.compression.answers import (
    DeploysView,
    DiffView,
    ErrorsView,
    LogsView,
    SlowTracesView,
    TraceView,
    View,
)
from copilot.engine.agent.compression.personal_data import masked
from copilot.engine.agent.contracts import Evidence, ToolFailure

_MIN_CHARS: Final = 12  # too short to tell a model anything


def foreign_texts(results: Sequence[Evidence | ToolFailure]) -> dict[str, tuple[str, ...]]:
    """Each text once, in the order of the evidence, with the ids of the answers that hold it.

    Personal data is masked already, so that it goes to no second provider.
    """
    found: dict[str, list[str]] = {}
    for item in results:
        if not isinstance(item, Evidence) or item.status != "ok":
            continue
        answer = read_answer(item)
        for text in _texts(answer.view) if answer else ():
            if len(text) >= _MIN_CHARS:
                ids = found.setdefault(masked(text), [])
                if item.evidence_id not in ids:
                    ids.append(item.evidence_id)
    return {text: tuple(ids) for text, ids in found.items()}


def _texts(view: View) -> Iterator[str]:
    """Metrics, the graph and the restarts hold names and numbers only."""
    values: Iterator[str | None] = iter(())
    if isinstance(view, LogsView):
        values = (
            text
            for line in view.lines
            for text in (line.message, line.error, line.detail, line.exception, line.app_frame, line.upstream)
        )
    elif isinstance(view, ErrorsView):
        values = (
            text
            for group in view.groups
            for text in (group.exception, group.example, group.upstream, *group.app_frames)
        )
    elif isinstance(view, DeploysView):
        values = (deploy.message for deploy in view.deploys)
    elif isinstance(view, DiffView):
        # Without the unchanged lines. File names and the text behind "@@" are shown to the model too.
        values = (line for line in view.diff.splitlines() if not line.startswith(" "))
    elif isinstance(view, TraceView):
        values = (text for step in view.spans for text in (step.op, step.error))
    elif isinstance(view, SlowTracesView):
        values = (
            text
            for trace in view.traces
            for text in (trace.root, trace.error_origin.op if trace.error_origin else None)
        )
    return (value for value in values if value)

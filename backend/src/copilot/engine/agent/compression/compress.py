"""The `Compressor` of the agent: reads the answers, renders them and keeps what fits."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from itertools import batched
from typing import Any, Final

from pydantic import ValidationError

from copilot.engine.agent.compression.answers import VIEWS, Unavailable
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Unit
from copilot.engine.agent.compression.budget import Page, Place, Selection, select
from copilot.engine.agent.compression.renderers import render
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import code_word, period, question
from copilot.engine.agent.contracts import (
    AlertFacts,
    Compressed,
    DroppedEvidence,
    Evidence,
    ShownEvidence,
    ToolFailure,
)

_QUESTIONS_PER_NOTE: Final = 4


def compress(items: Sequence[Evidence | ToolFailure], alert: AlertFacts, max_chars: int) -> Compressed:
    """See `Compressor`."""
    answers: list[Answer[Any]] = []  # Any: answers of all tools
    missing: dict[str, list[str]] = defaultdict(list)
    unreadable: list[DroppedEvidence] = []
    for item in _without_repeats(items):
        asked = question(item.request, alert.starts_at)
        if isinstance(item, ToolFailure):
            missing[f"no answer, {item.code.value}"].append(asked)
        elif item.status == "unavailable":
            missing[f"no data, {_reason(item)}"].append(asked)
        elif answer := read_answer(item):
            answers.append(answer)
        else:
            missing["answer not readable"].append(asked)
            unreadable.append(DroppedEvidence(evidence_id=item.evidence_id, what=f"not readable: {asked}"))
    scene = Scene.of(alert, answers)
    blocks = render(answers, scene)
    before = f"before = {period(*scene.before_window, scene.start)}" if scene.before_window else ""
    selection = select(Page(blocks, _notes(missing), before, max_chars))
    return Compressed(
        text=selection.text,
        shown=tuple(_shown(blocks, selection)),
        dropped=(*unreadable, *selection.dropped),
    )


def _notes(missing: Mapping[str, Sequence[str]]) -> list[str]:
    """Several questions per line, but not so many that a line has no room when space is short."""
    return [
        f"{reason}: {'; '.join(questions)}"
        for reason, asked in missing.items()
        for questions in batched(asked, _QUESTIONS_PER_NOTE)
    ]


def _without_repeats(items: Iterable[Evidence | ToolFailure]) -> Iterable[Evidence | ToolFailure]:
    seen: set[str] = set()
    for item in items:
        if isinstance(item, Evidence):
            if item.evidence_id in seen:
                continue
            seen.add(item.evidence_id)
        yield item


def read_answer(item: Evidence) -> Answer[Any] | None:
    """The answer as its tool sends it; None if it is something else."""
    try:
        return Answer(item, VIEWS[item.request.tool].model_validate_json(item.text))
    except ValidationError:
        return None


def _reason(item: Evidence) -> str:
    try:
        return code_word(Unavailable.model_validate_json(item.text).reason)
    except ValidationError:
        return "unknown"


def _shown(blocks: Sequence[Block], selection: Selection) -> Iterable[ShownEvidence]:
    """The facts of the kept units only: what was left out cannot be cited."""
    for number, block in enumerate(blocks):
        kept = [unit for index, unit in enumerate(block.units) if Place(number, index) in selection.kept]
        for evidence_id in block.ids if kept else ():
            facts = block.about
            for unit in kept:
                facts |= unit.facts.get(evidence_id, Facts())
            yield ShownEvidence(
                evidence_id=evidence_id,
                services=facts.services,
                connections=facts.connections,
                commits=facts.commits,
                excerpts=tuple(_excerpts(block, kept, evidence_id)),
            )


def _excerpts(block: Block, kept: Sequence[Unit], evidence_id: str) -> Iterable[str]:
    """The kept lines about this answer, the most needed first; its title when that says it all."""
    own = [unit for unit in kept if unit.text and (evidence_id in unit.facts or not unit.facts)]
    for unit in sorted(own, key=lambda unit: unit.rank):
        # The steps of a request are read one by one, the lines of a change only together.
        yield from unit.text.split("\n") if unit.is_whole else [" ".join(unit.text.split("\n"))]
    if not own:
        # The title of the later answer ends with what the earlier one says.
        yield block.title.partition(evidence_id)[2].strip(" :,;")

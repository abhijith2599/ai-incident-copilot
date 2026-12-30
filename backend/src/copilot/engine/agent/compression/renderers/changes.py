"""Deploys and what they changed."""

import re
from collections.abc import Iterator

from copilot.engine.agent.compression.answers import DeploysView, DiffView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank, Unit
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import clock, name, question, quoted
from copilot.engine.agent.compression.titles import title, whole_answer

_FILE_RE = re.compile(r"(?m)^(?=diff --git )")
_HUNK_RE = re.compile(r"(?m)^(?=@@ )")
# Only the new line number is kept: it ties a hunk to the "file:line" of an exception.
_POSITION_RE = re.compile(r"^@@ -\S+ \+([0-9]+)\S* @@")
# In front of the first hunk; the names are in the line above, and nobody can look up the blob ids.
_REPEATED_RE = re.compile(r"index |--- |\+\+\+ ")


def recent_deploys(answer: Answer[DeploysView], scene: Scene) -> Block:
    """All deploys of the window."""
    view = answer.view
    units = [
        Unit(
            text=f" {clock(deploy.deployed_at, scene.start)} {name(deploy.service)} commit "
            f"{name(deploy.commit)} {quoted(deploy.message)}",
            rank=Rank.CORE,
            kind="deploys",
            facts={answer.id: Facts.of(deploy.service, commit=deploy.commit)},
            label=f"{name(deploy.service)} {name(deploy.commit)}",
        )
        for deploy in view.deploys
    ]
    amount = f"{len(view.deploys)} deploys" if view.deploys else "no deploys"
    if view.omitted:
        amount += f" and {view.omitted} older ones not listed"
    elif view.truncated:
        amount += ", list incomplete"
    return Block(
        title=f"{title(answer, scene)}: {amount}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=tuple(units) or (whole_answer(answer, scene, Rank.CORE),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def diff(answer: Answer[DiffView], scene: Scene) -> Block:
    """The changed lines, one unit per hunk."""
    view = answer.view
    rank = Rank.QUIET_CHANGE if view.service in scene.quiet else Rank.STRONG
    facts = Facts.of(view.service, commit=view.commit)
    kind = f"hunks of the change {name(view.commit)} of {name(view.service)}"
    hunks = list(_hunks(view.diff))
    files = list(dict.fromkeys(file for file, _ in hunks))
    head = f"{answer.id} {question(answer.item.request, scene.start)}: "
    head += "changed lines" if hunks else "no changed lines"
    if len(files) == 1:
        head += f" of {files[0]}"
    units = [
        Unit(text="\n".join(lines if len(files) == 1 else [f" of {file}", *lines]), rank=rank, kind=kind)
        for file, lines in hunks
    ]
    if view.omitted_hunks:
        head += f", {view.omitted_hunks} more hunks not listed"
    elif view.truncated:
        head += ", incomplete"
    return Block(
        title=head,
        ids=(answer.id,),
        about=facts,
        units=tuple(units) or (whole_answer(answer, scene, rank),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def _hunks(text: str) -> Iterator[tuple[str, list[str]]]:
    """The file and the lines of each hunk, without unchanged lines. A file without hunks counts as one.

    A removed line can itself begin with "--", so what a line means depends on where it stands.
    """
    for section in _FILE_RE.split(text):
        if not section.strip():
            continue
        head, *bodies = _HUNK_RE.split(section)
        first, *rest = head.split("\n")
        file = quoted(first.rpartition(" b/")[2])
        notes = [f" {quoted(line)}" for line in rest if line and not _REPEATED_RE.match(line)]
        for body in bodies or [""]:
            lines = [
                f" {quoted(line)}"
                for line in _POSITION_RE.sub(r"@@ +\1", body).split("\n")
                if line and line[0] not in " \\"
            ]
            yield file, [*notes, *lines]
            notes = []

"""Slow requests, and one request step by step."""

from collections.abc import Sequence
from typing import Final

from copilot.engine.agent.compression.answers import Gap, SlowTrace, SlowTracesView, Step, TraceView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank, Unit
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import clock, name, number, question, quoted
from copilot.engine.agent.compression.titles import title, whole_answer

_SHOWN_TRACES: Final = 3
_SHORTEST_STEP_MS: Final = 1
_MAX_INDENT: Final = 20
_TELLING_GAP: Final = 0.5  # of the whole request; a smaller one does not explain why it was slow


def slow_traces(answer: Answer[SlowTracesView], scene: Scene) -> Block:
    """The slowest requests, each with what explains it."""
    shown = answer.view.traces[:_SHOWN_TRACES]
    amount = f"{answer.view.matched} requests match, the slowest:" if shown else "no such requests"
    units = [
        Unit(
            text=_slow_line(trace, scene),
            rank=Rank.USEFUL,
            kind="slow requests",
            facts={answer.id: _slow_facts(trace)},
        )
        for trace in shown
    ]
    return Block(
        title=f"{title(answer, scene)}: {amount}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=tuple(units) or (whole_answer(answer, scene, Rank.USEFUL),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def trace(answer: Answer[TraceView], scene: Scene) -> Block:
    """The steps as a tree. One unit, because a part of a tree explains nothing."""
    view = answer.view
    shown = [
        (index, step)
        for index, step in enumerate(view.spans)
        if step.ms >= _SHORTEST_STEP_MS or step.error is not None
    ]
    head = f"{answer.id} {question(answer.item.request, scene.start)}"
    head += f": {number(view.duration_ms)} ms from {clock(view.start, scene.start)}"
    head += "; each step: start, duration and own time (outside the steps below) in ms"
    if len(shown) < len(view.spans):
        head += f"; {len(view.spans) - len(shown)} steps under {_SHORTEST_STEP_MS} ms not shown"
    if view.hidden_spans:
        head += f"; {view.hidden_spans} more steps are missing, so own and unexplained times can be too high"
    facts = Facts()
    for _, step in shown:
        facts |= Facts.of(step.service, calls=step.target)
    return Block(
        title=head,
        ids=(answer.id,),
        about=Facts(),
        units=(
            Unit(
                text="\n".join(_step_line(step, _own_ms(view.spans, index)) for index, step in shown),
                rank=Rank.STEPS,
                kind=f"the steps of {question(answer.item.request, scene.start)}",
                is_whole=True,
                facts={answer.id: facts},
            ),
        ),
        asked_by_model=answer.item.request.asked_by_model,
    )


def _slow_line(trace: SlowTrace, scene: Scene) -> str:
    parts = [f"{number(trace.duration_ms)} ms at {clock(trace.start, scene.start)} {quoted(trace.root)}"]
    if trace.error:
        parts[0] += " FAILED"
    if gap := _telling_gap(trace):
        callee = "" if gap.callee_ms is None else f", {number(gap.callee_ms)} ms at the callee"
        parts.append(
            f"widest gap {name(gap.caller)} > {quoted(gap.target)} {number(gap.caller_ms)} ms{callee}"
        )
    if origin := trace.error_origin:
        called = f" calling {quoted(origin.target)}" if origin.target else ""
        parts.append(f"error from {name(origin.service)} {quoted(origin.op)}{called}")
    parts.append(f"trace {name(trace.trace_id)}")
    return f" {'; '.join(parts)}"


def _telling_gap(trace: SlowTrace) -> Gap | None:
    gap = trace.widest_gap
    if gap is None or gap.caller_ms - (gap.callee_ms or 0) < trace.duration_ms * _TELLING_GAP:
        return None
    return gap


def _slow_facts(trace: SlowTrace) -> Facts:
    facts = Facts()
    if gap := _telling_gap(trace):
        facts |= Facts.of(gap.caller, calls=gap.target)
    if origin := trace.error_origin:
        facts |= Facts.of(origin.service, calls=origin.target)
    return facts


def _step_line(step: Step, own_ms: float | None) -> str:
    words = [name(step.service), quoted(step.op)]
    if step.target:
        words.append(f"> {quoted(step.target)}")
    words.append(f"+{step.at_ms:.0f} {number(step.ms)}")
    if own_ms is not None:
        # The rest of a call can be the network or the queue of the other side, not only the caller's code.
        words.append(f"{'not explained by callee' if step.target else 'own'} {number(own_ms)}")
    if step.error is not None:
        words.append(f"FAILED {quoted(step.error)}")
    return " " * (min(step.depth, _MAX_INDENT) + 1) + " ".join(words)


def _own_ms(steps: Sequence[Step], index: int) -> float | None:
    """The time in which no step below was running; None if there is none below.

    Steps can overlap, so their times are not added up.
    """
    step = steps[index]
    children = []
    for later in steps[index + 1 :]:
        if later.depth <= step.depth:
            break
        if later.depth == step.depth + 1:
            children.append(later)
    if not children:
        return None
    covered, reached = 0.0, step.at_ms
    for child in sorted(children, key=lambda child: child.at_ms):
        end = min(child.end_ms, step.end_ms)
        covered += max(end - max(child.at_ms, reached), 0)
        reached = max(reached, end)
    return round(max(step.ms - covered, 0), 1)

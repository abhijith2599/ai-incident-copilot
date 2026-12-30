"""The service graph as one table: now, and before in brackets."""

from typing import Final

from copilot.engine.agent.compression.answers import Edge, GraphView
from copilot.engine.agent.compression.blocks import Block, Facts, Rank, Unit
from copilot.engine.agent.compression.compare import ComparedEdge, EdgeState, Pair, compare_edges
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import label, name, number, quoted
from copilot.engine.agent.compression.titles import has_usual_window, title, title_of_earlier, whole_answer

_COLUMNS: Final = "p95 is in ms at the caller/callee"
_KINDS: Final = {
    EdgeState.NEW: (Rank.CORE, "new connections"),
    EdgeState.GONE: (Rank.CORE, "connections that are gone"),
    EdgeState.CHANGED: (Rank.STRONG, "changed connections"),
    EdgeState.UNKNOWN: (Rank.USEFUL, "connections"),
    EdgeState.UNCHANGED: (Rank.UNCHANGED, "unchanged connections"),
}
# Where addresses change all the time, a long list of new ones must not push out everything else.
_CORE_CONNECTIONS: Final = 8


def service_graph(pair: Pair[GraphView], scene: Scene) -> Block:
    """One line per connection."""
    now, before = pair.now, pair.before
    head = f"{title(now, scene)}{_left_out(now.view)}"
    if before is not None:
        head += f"; {title_of_earlier(before, scene)}{_left_out(before.view)}, in brackets"
    edges = compare_edges(pair)
    units = [_unit(edge, pair, index) for index, edge in enumerate(_changes_first(edges))]
    return Block(
        title=f"{head}; {_COLUMNS}" if units else f"{head}: no calls",
        ids=(now.id,) if before is None else (now.id, before.id),
        about=Facts(),
        units=tuple(units) or (whole_answer(now, scene, Rank.STRONG),),
        asked_by_model=any(answer.item.request.asked_by_model for answer in (now, before) if answer),
        uses_before_window=before is not None and has_usual_window(before, scene),
    )


def _changes_first(edges: tuple[ComparedEdge, ...]) -> list[ComparedEdge]:
    return sorted(edges, key=lambda edge: _KINDS[edge.state][0])


def _left_out(view: GraphView) -> str:
    if view.omitted_edges:
        return f" ({view.omitted_edges} more connections not listed)"
    return " (list incomplete)" if view.truncated else ""


def _unit(edge: ComparedEdge, pair: Pair[GraphView], index: int) -> Unit:
    rank, kind = _KINDS[edge.state]
    if rank is Rank.CORE and index >= _CORE_CONNECTIONS:
        rank = Rank.USEFUL
    sides = {pair.now.id: edge.now} | ({pair.before.id: edge.before} if pair.before else {})
    known = edge.now or edge.before
    return Unit(
        text=_line(edge, pair),
        rank=rank,
        kind=kind,
        facts={
            evidence_id: Facts.of(side.caller, side.callee, calls=side.target)
            for evidence_id, side in sides.items()
            if side is not None
        },
        label=f"{name(known.caller)} > {label(known.target or known.callee or '')}" if known else None,
    )


def _line(edge: ComparedEdge, pair: Pair[GraphView]) -> str:
    known = edge.now or edge.before
    if known is None:
        raise ValueError("a connection needs at least one side")
    ends = [name(known.caller), ">"]
    ends += [name(known.callee)] if known.callee else []
    ends += [quoted(known.target)] if known.target else []
    absent = "?" if edge.state is EdgeState.UNKNOWN else "-"
    now = _side(edge.now, pair.now.view, absent)
    if pair.before:
        earlier = _side(edge.before, pair.before.view, absent)
        now = [f"{value} ({old})" for value, old in zip(now, earlier, strict=True)]
    columns = [f"{unit} {value}" for unit, value in zip(("calls/min", "failed", "p95"), now, strict=True)]
    mark = f" {edge.state.value}" if edge.state in (EdgeState.NEW, EdgeState.GONE) else ""
    return f" {' '.join(ends)}{mark}: {', '.join(columns)}"


def _side(edge: Edge | None, view: GraphView, absent: str) -> list[str]:
    if edge is None:
        return [absent] * 3
    # Without failures the calls add nothing: they follow from the rate and the window.
    failed = f"{edge.errors}/{edge.calls}" if edge.errors else "0"
    if edge.unsampled_errors:
        failed += f" and {edge.unsampled_errors} outside the sample"
    # A database reports no times of its own, which needs no "?" in every line.
    callee = "" if edge.callee is None else f"/{_ms(edge.callee_p95_ms)}"
    return [number(edge.calls / view.window.minutes), failed, f"{_ms(edge.caller_p95_ms)}{callee}"]


def _ms(value: float | None) -> str:
    return "?" if value is None else number(value)

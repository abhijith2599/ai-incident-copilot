"""One small renderer per tool. Together they turn all readable answers into blocks."""

from collections.abc import Callable, Sequence
from typing import Any, Final

from copilot.engine.agent.compression.blocks import Answer, Block
from copilot.engine.agent.compression.compare import Pair, pair_up
from copilot.engine.agent.compression.renderers.changes import diff, recent_deploys
from copilot.engine.agent.compression.renderers.errors import error_signatures
from copilot.engine.agent.compression.renderers.graph import service_graph
from copilot.engine.agent.compression.renderers.logs import log_errors
from copilot.engine.agent.compression.renderers.metrics import metric, restarts
from copilot.engine.agent.compression.renderers.traces import slow_traces, trace
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.mcp_server.contracts import ToolName

# Any: each renderer takes the view of its own tool, which `VIEWS` guarantees.
_SINGLE: Final[dict[ToolName, Callable[[Answer[Any], Scene], Block]]] = {
    ToolName.LOG_ERRORS: log_errors,
    ToolName.ERROR_RATE: metric,
    ToolName.LATENCY_P95: metric,
    ToolName.CPU_CORES: metric,
    ToolName.DB_CONNECTIONS: metric,
    ToolName.CONTAINER_RESTARTS: restarts,
    ToolName.SLOW_TRACES: slow_traces,
    ToolName.GET_TRACE: trace,
    ToolName.RECENT_DEPLOYS: recent_deploys,
    ToolName.DIFF: diff,
}
_COMPARED: Final[dict[ToolName, Callable[[Pair[Any], Scene], Block]]] = {
    ToolName.ERROR_SIGNATURES: error_signatures,
    ToolName.SERVICE_GRAPH: service_graph,
}


def render(answers: Sequence[Answer[Any]], scene: Scene) -> list[Block]:
    """The blocks, each at the place of its first answer."""
    placed: dict[str, Block] = {}
    subjects: dict[tuple[ToolName, str | None], list[Answer[Any]]] = {}
    for answer in answers:
        tool = answer.item.request.tool
        if tool in _COMPARED:
            subjects.setdefault((tool, answer.service), []).append(answer)
        else:
            placed[answer.id] = _SINGLE[tool](answer, scene)
    for (tool, _), group in subjects.items():
        for pair in pair_up(group, scene.start):
            first = next(answer for answer in group if answer in (pair.now, pair.before))
            placed[first.id] = _COMPARED[tool](pair, scene)
    return [placed[answer.id] for answer in answers if answer.id in placed]

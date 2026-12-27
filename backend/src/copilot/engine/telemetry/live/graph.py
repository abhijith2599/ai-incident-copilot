"""Build the service graph from a scan."""

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.analysis.graph import ServiceGraph
from copilot.engine.telemetry.live.scan import TraceScan

log = get_logger(__name__)


async def read_graph(scan: TraceScan, deadline: float) -> ServiceGraph:
    """The graph of the traces of `scan`.

    When the scan is only a sample, the failed traces of the rest are looked for until `deadline`. They are
    kept apart: added to an even sample, they would raise the share of errors and the durations.
    """
    graph = ServiceGraph()
    async for spans in scan.traces():
        graph.add(spans)
    if scan.truncated:
        try:
            async for spans in scan.failures(deadline).traces():
                graph.add_failure(spans)
        except NoAnswerError:
            log.warning("graph_failures_not_read")  # the sample is still an answer
    return graph

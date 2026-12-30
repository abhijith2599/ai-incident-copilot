"""How bad it is: the alerted metric now against its usual level."""

from collections.abc import Iterable

from copilot.engine.agent.compression.answers import MetricView
from copilot.engine.agent.compression.scene import baseline_end
from copilot.engine.agent.compression.series import find_change, usual_level
from copilot.engine.agent.contracts import SYMPTOM_LATENCY, AlertFacts, Evidence, Impact, ToolFailure
from copilot.engine.agent.overview import answers_of
from copilot.engine.mcp_server.contracts import ToolName


def impact_of(alert: AlertFacts, items: Iterable[Evidence | ToolFailure]) -> Impact | None:
    """Read it from the planned answer; None when the metric or its usual level is not known."""
    tool = ToolName.LATENCY_P95 if alert.symptom == SYMPTOM_LATENCY else ToolName.ERROR_RATE
    for answer in answers_of(items, MetricView, tool):
        before = usual_level(answer.view, baseline_end(alert))
        if answer.service != alert.service or before is None:
            continue
        change = find_change(tool, answer.view, baseline_end(alert))
        last = answer.view.series.last
        return Impact(
            metric=tool.value,
            unit=answer.view.series.unit,
            before=before,
            now=last.value,
            now_at=last.at,
            began_at=change.began_at if change else None,
            is_ongoing=change is not None and change.is_ongoing,
            evidence_id=answer.id,
        )
    return None

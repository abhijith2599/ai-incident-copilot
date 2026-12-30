"""The calls that are made without asking a model. Minutes count from the start of the alert.

What breaks a service starts a minute or two before its alert. A window of "before" therefore ends well
before the alert, or it would already hold the problem and hide it.
"""

from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any, Final, NamedTuple

from pydantic import ValidationError

from copilot.engine.agent.contracts import SYMPTOM_ERRORS, RunRequest, ToolRequest
from copilot.engine.mcp_server.contracts import ToolName


class Minutes(NamedTuple):
    """A window around the start of the alert."""

    start: int
    end: int


BEFORE: Final = Minutes(-15, -5)
SINCE_ALERT: Final = Minutes(0, 3)
AROUND_ALERT: Final = Minutes(-5, 3)
WITH_BASELINE: Final = Minutes(-10, 3)
WHOLE: Final = Minutes(-15, 3)
DEPLOYS: Final = Minutes(-60, 3)
_USUAL: Final = {
    ToolName.SERVICE_GRAPH: SINCE_ALERT,
    ToolName.SLOW_TRACES: SINCE_ALERT,
    ToolName.ERROR_SIGNATURES: AROUND_ALERT,
    ToolName.LOG_ERRORS: AROUND_ALERT,
    ToolName.RECENT_DEPLOYS: DEPLOYS,
}


def window(run: RunRequest, minutes: Minutes) -> dict[str, str]:
    """As tool arguments; never beyond "now"."""
    began = run.alert.starts_at
    end = min(began + timedelta(minutes=minutes.end), run.as_of)
    return {"start": (began + timedelta(minutes=minutes.start)).isoformat(), "end": end.isoformat()}


def usual_window(run: RunRequest, tool: ToolName) -> dict[str, str]:
    """For a check of the model that names no time; a longer one would mix in the time before."""
    return window(run, _USUAL.get(tool, WHOLE))


def triage_calls(run: RunRequest) -> tuple[ToolRequest, ...]:
    """An overview: the alerted metric, who calls whom, and what was deployed."""
    service = run.alert.service
    return (
        _call(ToolName.ERROR_RATE, service=service, **window(run, WITH_BASELINE)),
        _call(ToolName.LATENCY_P95, service=service, **window(run, WITH_BASELINE)),
        _call(ToolName.SERVICE_GRAPH, **window(run, BEFORE)),
        _call(ToolName.SERVICE_GRAPH, **window(run, SINCE_ALERT)),
        _call(ToolName.RECENT_DEPLOYS, **window(run, DEPLOYS)),
    )


def service_calls(run: RunRequest, services: Iterable[str]) -> tuple[ToolRequest, ...]:
    """The same questions about every service."""
    questions = (
        (ToolName.ERROR_SIGNATURES, BEFORE),
        (ToolName.ERROR_SIGNATURES, AROUND_ALERT),
        (ToolName.CONTAINER_RESTARTS, WHOLE),
    )
    return tuple(
        _call(tool, service=service, **window(run, minutes))
        for service in services
        for tool, minutes in questions
    )


def slow_requests(run: RunRequest) -> ToolRequest:
    """The slowest requests, or the slowest failing ones, through the alerted service."""
    only_failed = {"errors_only": True} if run.alert.symptom == SYMPTOM_ERRORS else {}
    return _call(ToolName.SLOW_TRACES, service=run.alert.service, **only_failed, **window(run, SINCE_ALERT))


def metric_calls(run: RunRequest, tool: ToolName, services: Iterable[str]) -> tuple[ToolRequest, ...]:
    """One metric of some services, with its level before."""
    return tuple(_call(tool, service=service, **window(run, WHOLE)) for service in services)


def from_answer(tool: ToolName, arguments: Mapping[str, str]) -> ToolRequest | None:
    """A call with values from an earlier answer; None if they are no valid arguments."""
    try:
        return _call(tool, **arguments)
    except ValidationError:
        return None


def _call(tool: ToolName, **arguments: Any) -> ToolRequest:  # Any: they depend on the tool
    return ToolRequest(tool=tool, arguments=arguments)

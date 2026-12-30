"""Which tools are called without asking a model, and which of the model's wishes are granted."""

from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any, Final

from copilot.engine.agent.contracts import (
    MAX_WANTED_CHECKS,
    RejectedCheck,
    RunRequest,
    ToolRequest,
    WantedCheck,
)
from copilot.engine.mcp_server.contracts import CATALOGUE, ToolName, WindowArgs

AFTER_ALERT: Final = 3
DEPLOY_LOOKBACK: Final = -60


def triage_calls(run: RunRequest) -> tuple[ToolRequest, ...]:
    """An overview around the alert."""
    service = {"service": run.alert.service}
    return (
        _planned(ToolName.ERROR_RATE, run, -10, **service),
        _planned(ToolName.LATENCY_P95, run, -10, **service),
        _planned(ToolName.SERVICE_GRAPH, run, 0),
        _planned(ToolName.RECENT_DEPLOYS, run, DEPLOY_LOOKBACK),
    )


def service_calls(run: RunRequest, services: Iterable[str]) -> tuple[ToolRequest, ...]:
    """The same questions about every service."""
    return tuple(
        _planned(tool, run, start, service=service)
        for service in services
        for tool, start in ((ToolName.ERROR_SIGNATURES, -5), (ToolName.CONTAINER_RESTARTS, -15))
    )


def grant_checks(
    wanted: Sequence[WantedCheck], run: RunRequest, asked: Iterable[ToolRequest]
) -> tuple[tuple[ToolRequest, ...], list[RejectedCheck]]:
    """Turn the model's wishes into valid calls; what is invalid, repeated or too much is never sent."""
    known = {request.fingerprint for request in asked}
    granted: list[ToolRequest] = []
    rejected: list[RejectedCheck] = []
    for check in wanted:
        request = _requested(check, run)
        if request is None:
            reason = "not a valid call"
        elif request.fingerprint in known:
            reason = "already asked"
        elif len(granted) == MAX_WANTED_CHECKS:
            reason = "too many checks"
        else:
            known.add(request.fingerprint)
            granted.append(request)
            continue
        rejected.append(RejectedCheck(check=check, reason=reason))
    return tuple(granted), rejected


def _planned(tool: ToolName, run: RunRequest, start: int, **arguments: str) -> ToolRequest:
    return ToolRequest(tool=tool, arguments=arguments | _window(run, start))


def _window(run: RunRequest, start: int) -> dict[str, str]:
    """From `start` minutes after the alert; never beyond "now"."""
    began = run.alert.starts_at
    end = min(began + timedelta(minutes=AFTER_ALERT), run.as_of)
    return {"start": (began + timedelta(minutes=start)).isoformat(), "end": end.isoformat()}


def _requested(check: WantedCheck, run: RunRequest) -> ToolRequest | None:
    given = check.model_dump(exclude={"tool", "reason"}, exclude_none=True)
    try:
        tool = ToolName(check.tool)
        usual: dict[str, Any] = _window(run, -15) if issubclass(CATALOGUE[tool], WindowArgs) else {}
        return ToolRequest(tool=tool, arguments=usual | given, asked_by_model=True)
    except ValueError:  # an unknown tool; pydantic's ValidationError is one too
        return None

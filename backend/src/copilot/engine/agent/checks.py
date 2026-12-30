"""Which of the model's wishes are granted. Whatever is refused is never sent, and the report says so."""

from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from copilot.engine.agent.call_plan import usual_window
from copilot.engine.agent.contracts import (
    MAX_WANTED_CHECKS,
    RejectedCheck,
    RunRequest,
    ToolRequest,
    WantedCheck,
)
from copilot.engine.mcp_server.contracts import CATALOGUE, ToolName, WindowArgs


class Refusal(StrEnum):
    """Why a check was not made."""

    INVALID = "not a valid call"
    UNKNOWN_SERVICE = "not a service it may ask about"
    REPEATED = "already asked"
    TOO_MANY = "too many checks"
    LAST_ROUND = "no round left"


def grant_checks(
    wanted: Sequence[WantedCheck],
    run: RunRequest,
    asked: Iterable[ToolRequest],
    *,
    services: Collection[str],
    is_last_round: bool,
) -> tuple[tuple[ToolRequest, ...], list[RejectedCheck]]:
    """The calls to make, and the checks that are refused. The server checks the same things once more."""
    known = {request.fingerprint for request in asked}
    granted: list[ToolRequest] = []
    rejected: list[RejectedCheck] = []
    for check in wanted:
        request = _request(check, run)
        if request is None:
            reason = Refusal.INVALID
        elif request.arguments.get("service", run.alert.service) not in {run.alert.service, *services}:
            reason = Refusal.UNKNOWN_SERVICE
        elif request.fingerprint in known:
            reason = Refusal.REPEATED
        elif is_last_round:
            reason = Refusal.LAST_ROUND
        elif len(granted) == MAX_WANTED_CHECKS:
            reason = Refusal.TOO_MANY
        else:
            known.add(request.fingerprint)
            granted.append(request)
            continue
        rejected.append(RejectedCheck(check=check, reason=reason.value))
    return tuple(granted), rejected


def _request(check: WantedCheck, run: RunRequest) -> ToolRequest | None:
    given: dict[str, Any] = check.model_dump(exclude={"tool", "reason"}, exclude_none=True)
    try:
        tool = ToolName(check.tool)
        if issubclass(CATALOGUE[tool], WindowArgs):
            given = usual_window(run, tool) | given
            given["end"] = min(_utc(given["end"]), run.as_of)
            given["start"] = _utc(given["start"])
        return ToolRequest(tool=tool, arguments=given, asked_by_model=True)
    # An unknown tool or a time that is none; pydantic's ValidationError is a ValueError too. OverflowError:
    # a time zone moves the first or last day of the calendar out of it.
    except (ValueError, OverflowError):
        return None


def _utc(text: str) -> datetime:
    """The model is told that times are in UTC, so one without a zone is taken as that."""
    moment = datetime.fromisoformat(text)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)

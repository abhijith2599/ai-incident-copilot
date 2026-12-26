"""`recent_deploys`: what was deployed, and when."""

import asyncio
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.mcp_server.contracts import DeploysArgs
from copilot.engine.mcp_server.tools.answer import Moment, Part, Period, Unavailable, WindowAnswer, fit
from copilot.engine.mcp_server.tools.text import clean_line
from copilot.engine.telemetry.models import DeployMarker, QueryResult, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

_SHORT_SHA_CHARS: Final = 12


class Deploy(Part):
    """One deploy. The short commits are accepted by `diff`; without a previous one it is the first."""

    service: str
    deployed_at: Moment
    commit: str
    previous_commit: str | None = None
    message: str


class RecentDeploysAnswer(WindowAnswer):
    """The deploys, newest first."""

    omitted: int | None = None
    deploys: list[Deploy]


async def recent_deploys(
    provider: TelemetryProvider, args: DeploysArgs, services: AbstractSet[str]
) -> RecentDeploysAnswer | Unavailable:
    """The deploys of one service, or of every service the caller may see."""
    if args.service is not None and args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    result = await provider.deploys(args.window, args.service)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result, args, services)


def _compose(
    result: QueryResult[DeployMarker], args: DeploysArgs, services: AbstractSet[str]
) -> RecentDeploysAnswer:
    visible = [marker for marker in result.items if marker.service in services]
    newest_first = sorted(visible, key=lambda marker: marker.deployed_at, reverse=True)
    deploys = [_deploy(marker) for marker in newest_first]

    def build(shown: int) -> RecentDeploysAnswer:
        return RecentDeploysAnswer(
            window=Period.of(result, args.window),
            truncated=shown < len(deploys) or result.truncated,
            omitted=len(deploys) - shown or None,
            deploys=deploys[:shown],
        )

    return fit(build, len(deploys))


def _deploy(marker: DeployMarker) -> Deploy:
    return Deploy(
        service=marker.service,
        deployed_at=marker.deployed_at,
        commit=marker.commit_sha[:_SHORT_SHA_CHARS],
        previous_commit=marker.previous_sha[:_SHORT_SHA_CHARS] if marker.previous_sha else None,
        message=clean_line(marker.message),
    )

"""`error_signatures`: what fails in one service, grouped by cause."""

import asyncio
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.mcp_server.contracts import ServiceWindowArgs
from copilot.engine.mcp_server.tools.answer import Moment, Part, Period, Unavailable, WindowAnswer, fit
from copilot.engine.mcp_server.tools.text import clean_line, clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.evidence import ErrorReport, ErrorSignature
from copilot.engine.telemetry.models import LogLevel, QueryResult, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

_SHOWN_TRACE_IDS: Final = 2


class ErrorGroup(Part):
    """Failures with one cause: `occurrences` counts failures and `lines` the log lines about them."""

    level: LogLevel
    exception: str | None = None
    example: str
    app_frames: list[str] | None = None
    upstream: str | None = None
    http_status: int | None = None
    occurrences: int
    lines: int
    first_seen: Moment
    last_seen: Moment
    trace_ids: list[str] | None = None


class ErrorSignaturesAnswer(WindowAnswer):
    """The groups, errors before warnings and the most frequent first."""

    service: str
    lines_by_level: dict[LogLevel, int]
    omitted_groups: int | None = None
    omitted_groups_at_least: int | None = None
    groups: list[ErrorGroup]


async def error_signatures(
    provider: TelemetryProvider, args: ServiceWindowArgs, services: AbstractSet[str]
) -> ErrorSignaturesAnswer | Unavailable:
    """The error groups of one service and how many lines it logged at each level."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    result = await provider.error_signatures(args.service, args.window)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result, args, Visibility.of(provider, services))


def _compose(
    result: QueryResult[ErrorReport], args: ServiceWindowArgs, visibility: Visibility
) -> ErrorSignaturesAnswer:
    report = result.items[0]
    groups = [_group(signature, visibility) for signature in report.signatures]

    def build(shown: int) -> ErrorSignaturesAnswer:
        left_out = len(groups) - shown or None
        return ErrorSignaturesAnswer(
            window=Period.of(result, args.window),
            truncated=shown < len(groups) or result.truncated,
            service=args.service,
            lines_by_level=report.lines_by_level,
            omitted_groups=None if result.truncated else left_out,
            omitted_groups_at_least=left_out if result.truncated else None,
            groups=groups[:shown],
        )

    return fit(build, len(groups))


def _group(signature: ErrorSignature, visibility: Visibility) -> ErrorGroup:
    return ErrorGroup(
        level=signature.level,
        exception=clean_name(signature.exception_type) if signature.exception_type else None,
        example=clean_line(signature.example),
        app_frames=[clean_name(frame) for frame in signature.app_frames] or None,
        upstream=visibility.address(signature.upstream),
        http_status=signature.http_status,
        occurrences=signature.occurrences,
        lines=signature.lines,
        first_seen=signature.first_seen,
        last_seen=signature.last_seen,
        trace_ids=[clean_name(trace_id) for trace_id in signature.trace_ids[:_SHOWN_TRACE_IDS]] or None,
    )

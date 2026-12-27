"""`diff`: what a deployed commit changed for its service."""

import asyncio
import re
from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from copilot.engine.mcp_server.contracts import DiffArgs
from copilot.engine.mcp_server.tools.answer import Answer, Unavailable, fit
from copilot.engine.mcp_server.tools.text import clean_code, clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.evidence import CommitDiff
from copilot.engine.telemetry.limits import TRUNCATION_MARK
from copilot.engine.telemetry.models import QueryResult, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

# A change is read as a whole, so it may take more room than a list of measurements.
_DIFF_TARGET: Final = 4_500
_MAX_HUNK_CHARS: Final = 2_000
_MAX_HEADER_CHARS: Final = 400
_MAX_LINE_CHARS: Final = 300
_MAX_FILE_NAMES: Final = 8
_FILE_HEADER: Final = "diff --git "
_HUNK_HEADER: Final = "@@ "
_CUT: Final = "[{count} more lines left out]\n"
# Rarely what broke a service, and often long.
_SECONDARY_RE = re.compile(r"(^|/)(tests?|docs?)/|\.(md|lock|txt|snap)$|lock\.(json|yaml)$")


@dataclass(frozen=True, slots=True)
class _Hunk:
    path: str
    file_header: str
    text: str


class DiffAnswer(Answer):
    """`diff` has whole hunks; `other_files` changed in the same commit but belong to other services."""

    service: str
    commit: str
    files: list[str]
    omitted_files: int | None = None
    other_files: list[str] | None = None
    omitted_other_files: int | None = None
    omitted_hunks: int | None = None
    diff: str


async def diff(
    provider: TelemetryProvider, args: DiffArgs, services: AbstractSet[str]
) -> DiffAnswer | Unavailable:
    """The change of one deploy. A commit that was not deployed for the service is not found."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    result = await provider.commit_diff(args.service, args.commit)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result, args, Visibility.of(provider, services))


def _compose(result: QueryResult[CommitDiff], args: DiffArgs, visibility: Visibility) -> DiffAnswer:
    change = result.items[0]
    hunks = list(_hunks(clean_code(change.diff)))
    ranked = sorted(range(len(hunks)), key=lambda index: (_is_secondary(hunks[index]), index))
    files = list(dict.fromkeys(clean_name(hunk.path) for hunk in hunks if hunk.path))
    others = [
        clean_name(path)
        for path in change.other_files
        if visibility.hidden.isdisjoint(PurePosixPath(path).parts)
    ]

    def build(shown: int) -> DiffAnswer:
        return DiffAnswer(
            truncated=shown < len(hunks) or result.truncated,
            service=args.service,
            commit=args.commit,
            files=files[:_MAX_FILE_NAMES],
            omitted_files=max(len(files) - _MAX_FILE_NAMES, 0) or None,
            other_files=others[:_MAX_FILE_NAMES] or None,
            omitted_other_files=max(len(others) - _MAX_FILE_NAMES, 0) or None,
            omitted_hunks=len(hunks) - shown or None,
            diff=_join([hunks[index] for index in sorted(ranked[:shown])]),
        )

    return fit(build, len(hunks), _DIFF_TARGET)


def _hunks(text: str) -> Iterator[_Hunk]:
    """The hunks of a git diff. A file without any (renamed, binary) counts as one."""
    for section in re.split(rf"(?m)^(?={re.escape(_FILE_HEADER)})", text):
        if not section.strip():
            continue
        header, *bodies = re.split(rf"(?m)^(?={re.escape(_HUNK_HEADER)})", section)
        path = header.partition("\n")[0].rpartition(" b/")[2] if header.startswith(_FILE_HEADER) else ""
        for body in bodies or [""]:
            yield _Hunk(path, _shorten(header, _MAX_HEADER_CHARS), _shorten(body, _MAX_HUNK_CHARS))


def _is_secondary(hunk: _Hunk) -> bool:
    return _SECONDARY_RE.search(hunk.path) is not None


def _shorten(text: str, limit: int) -> str:
    """Whole lines up to the limit, and how many are missing. A minified line is cut on its own."""
    lines = [
        line if len(line) <= _MAX_LINE_CHARS else line[:_MAX_LINE_CHARS] + f"{TRUNCATION_MARK}\n"
        for line in text.splitlines(keepends=True)
    ]
    size = 0
    for index, line in enumerate(lines):
        size += len(line)
        if size > limit:
            return "".join(lines[:index]) + _CUT.format(count=len(lines) - index)
    return "".join(lines)


def _join(hunks: Sequence[_Hunk]) -> str:
    parts: list[str] = []
    previous = None
    for hunk in hunks:
        if (hunk.path, hunk.file_header) != previous:
            parts.append(hunk.file_header)
        parts.append(hunk.text)
        previous = (hunk.path, hunk.file_header)
    return "".join(parts)

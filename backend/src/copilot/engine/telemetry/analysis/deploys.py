"""Which deploys answer a question, and what part of a diff concerns the service."""

import re
from collections.abc import Iterable, Iterator, Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime
from io import StringIO
from itertools import takewhile
from pathlib import PurePosixPath
from typing import Final

from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.evidence import CommitDiff
from copilot.engine.telemetry.limits import COMMIT_SHA_PATTERN
from copilot.engine.telemetry.models import DeployMarker, TimeWindow, UnavailableReason

_SHA_RE = re.compile(COMMIT_SHA_PATTERN)
_FILE_HEADER: Final = "diff --git "
_SIDES: Final = ("--- ", "+++ ")
_PATH_PREFIXES: Final = (*_SIDES, "rename from ", "rename to ")
_NO_FILE: Final = "/dev/null"  # the other side of an added or deleted file


def select_deploys[D: DeployMarker](
    deploys: Iterable[D], window: TimeWindow, service: str | None = None
) -> list[D]:
    """The deploys inside `window`, oldest first, of one service or of all."""
    hits = (d for d in deploys if window.start <= d.deployed_at < window.end and service in (None, d.service))
    return sorted(hits, key=_by_time)


def find_deploy[D: DeployMarker](deploys: Iterable[D], service: str, commit_sha: str) -> D:
    """The latest deploy of `commit_sha` (or its prefix) for `service` that replaced another commit.

    Raises `NoAnswerError`. A commit deployed only for another service looks exactly like an unknown one, so
    the answer reveals nothing about it.
    """
    if not _SHA_RE.fullmatch(commit_sha):
        raise NoAnswerError(UnavailableReason.NOT_FOUND)
    hits = [d for d in deploys if d.service == service and d.commit_sha.startswith(commit_sha)]
    if len({deploy.commit_sha for deploy in hits}) > 1:
        raise NoAnswerError(UnavailableReason.AMBIGUOUS)
    replacing = [deploy for deploy in hits if deploy.previous_sha is not None]
    if not replacing:
        raise NoAnswerError(UnavailableReason.NOT_FOUND)
    return max(replacing, key=_by_time)


def split_diff(diff: str, service: str, services: AbstractSet[str]) -> CommitDiff:
    """Keep the change of `service` and of shared code; only name files inside another service's folder."""
    others = services - {service}
    kept: list[str] = []
    named: list[str] = []
    for section in _sections(diff):
        paths = _paths(section)
        # A file moved out of or into another service's folder is that service's business too.
        if any(not others.isdisjoint(PurePosixPath(path).parts) for path in paths):
            named.append(paths[-1])
        else:
            kept.extend(section)
    return CommitDiff(diff="".join(kept), other_files=named)


def _by_time(deploy: DeployMarker) -> tuple[datetime, str, str]:
    return deploy.deployed_at, deploy.service, deploy.commit_sha


def _sections(diff: str) -> Iterator[list[str]]:
    """The lines of each file's part of a git diff."""
    lines: list[str] = []
    # Only "\n" ends a line of a diff; `splitlines` would also split inside the text of a changed line.
    for line in StringIO(diff, newline="\n"):
        if line.startswith(_FILE_HEADER) and lines:
            yield lines
            lines = []
        lines.append(line)
    if lines:
        yield lines


def _paths(section: Sequence[str]) -> list[str]:
    """The old and the new path of a file, as far as its header names them."""
    paths: list[str] = []
    for line in takewhile(lambda line: not line.startswith("@@"), section):
        prefix = next((prefix for prefix in _PATH_PREFIXES if line.startswith(prefix)), None)
        path = line.removeprefix(prefix).strip().strip('"') if prefix else _NO_FILE
        if path != _NO_FILE:
            paths.append(path.removeprefix("a/").removeprefix("b/") if prefix in _SIDES else path)
    if not paths and section[0].startswith(_FILE_HEADER):
        # Binary files and mode changes name the same path twice: "a/<path> b/<path>".
        both = section[0].removeprefix(_FILE_HEADER).strip()
        paths.append(both[: len(both) // 2].strip('"').removeprefix("a/"))
    return paths

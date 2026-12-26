"""Which deploys answer a question, and what part of a diff concerns the service."""

import re
from collections.abc import Iterable, Iterator
from collections.abc import Set as AbstractSet
from pathlib import PurePosixPath
from typing import Final

from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.evidence import CommitDiff
from copilot.engine.telemetry.limits import COMMIT_SHA_PATTERN
from copilot.engine.telemetry.models import DeployMarker, TimeWindow, UnavailableReason

_SHA_RE = re.compile(COMMIT_SHA_PATTERN)
_FILE_HEADER: Final = "diff --git "


def select_deploys[D: DeployMarker](
    deploys: Iterable[D], window: TimeWindow, service: str | None = None
) -> list[D]:
    """The deploys inside `window`, oldest first, of one service or of all."""
    hits = (d for d in deploys if window.start <= d.deployed_at < window.end and service in (None, d.service))
    return sorted(hits, key=lambda deploy: deploy.deployed_at)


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
    return max(replacing, key=lambda deploy: deploy.deployed_at)


def split_diff(diff: str, service: str, services: AbstractSet[str]) -> CommitDiff:
    """Keep the change of `service` and of shared code; only name files inside another service's folder."""
    others = services - {service}
    kept: list[str] = []
    named: list[str] = []
    for path, section in _sections(diff):
        if path is not None and not others.isdisjoint(PurePosixPath(path).parts):
            named.append(path)
        else:
            kept.append(section)
    return CommitDiff(diff="".join(kept), other_files=named)


def _sections(diff: str) -> Iterator[tuple[str | None, str]]:
    """Each file's part of a git diff with its new path; text before the first header has no path."""
    path: str | None = None
    lines: list[str] = []
    for line in diff.splitlines(keepends=True):
        if line.startswith(_FILE_HEADER):
            if lines:
                yield path, "".join(lines)
            path, lines = line.rstrip().rpartition(" b/")[2], []
        lines.append(line)
    if lines:
        yield path, "".join(lines)

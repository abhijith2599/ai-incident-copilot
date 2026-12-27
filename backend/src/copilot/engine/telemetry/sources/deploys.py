"""Deploy markers and diffs from the annotated `deploy/<service>/<ts>` tags of the deploy repo."""

import asyncio
import re
from itertools import batched
from pathlib import Path
from typing import Annotated, Final, NamedTuple

from pydantic import BaseModel, StringConstraints, ValidationError

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.deploys import select_deploys
from copilot.engine.telemetry.limits import (
    COMMIT_SHA_PATTERN,
    MAX_DIFF_BYTES,
    SERVICE_NAME_PATTERN,
    TRUNCATION_MARK,
)
from copilot.engine.telemetry.models import DeployMarker, TimeWindow, UtcDatetime
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.result import Fetched

SOURCE_NAME: Final = "deploys"
TAG_PREFIX: Final = "refs/tags/deploy/"
DEFAULT_TIMEOUT_S: Final = 10.0
_SHA_RE = re.compile(COMMIT_SHA_PATTERN)
# "*" reads the tagged commit. NUL separates the fields because a tag message can hold any other character.
_TAG_FORMAT: Final = "%(refname)%00%(*objectname)%00%(*subject)%00%(contents)%00"
# The user's git config must not change the diff or run a helper program.
_DIFF_FLAGS: Final = ("--no-ext-diff", "--no-textconv", "--no-color")

log = get_logger(__name__)
Sha = Annotated[str, StringConstraints(pattern=COMMIT_SHA_PATTERN)]


class _TagMessage(BaseModel):
    service: Annotated[str, StringConstraints(pattern=SERVICE_NAME_PATTERN)]
    sha: Sha
    previous_sha: Sha | None = None
    deployed_at: UtcDatetime
    image: str


class _Tag(NamedTuple):
    ref: str
    commit: str
    subject: str
    message: str


class GitTagDeploySource:
    """Read-only view of the ShopLite deploy repo."""

    def __init__(self, repo: Path, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        """Read from `repo`; a git command running longer than `timeout_s` is killed."""
        self._repo = repo
        self._timeout_s = timeout_s

    async def deploys(self, window: TimeWindow) -> list[DeployMarker]:
        """Deploys in `window` (end exclusive), oldest first."""
        return select_deploys(await self.history(), window)

    async def history(self) -> list[DeployMarker]:
        """Every deploy ever made, in no particular order. Tags with a malformed message are skipped."""
        output = await self._git("for-each-ref", f"--format={_TAG_FORMAT}", TAG_PREFIX)
        return [marker for tag in _split_tags(_decode(output)) if (marker := _to_marker(tag))]

    async def diff(self, previous_sha: str, sha: str) -> Fetched[str]:
        """The change between two commits as one item of at most `MAX_DIFF_BYTES` bytes."""
        for value in (previous_sha, sha):
            if not _SHA_RE.fullmatch(value):
                raise ValueError(f"invalid commit sha {value!r}")
        output = await self._git("diff", *_DIFF_FLAGS, "--end-of-options", previous_sha, sha, "--")
        text, truncated = _cap(_decode(output))
        return Fetched([text], truncated)

    async def _git(self, command: str, *args: str) -> bytes:
        # An explicit --git-dir stops git from falling back to the repository that contains this folder.
        prefix = ("--no-pager", f"--git-dir={self._repo.absolute() / '.git'}")
        try:
            process = await asyncio.create_subprocess_exec(
                "git",
                *prefix,
                command,
                *args,
                cwd=self._repo,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        # NotImplementedError: a Windows selector event loop cannot start subprocesses.
        except (OSError, NotImplementedError) as exc:
            raise source_error(SOURCE_NAME, f"cannot run git ({type(exc).__name__})") from exc
        try:
            async with asyncio.timeout(self._timeout_s):
                output, _ = await process.communicate()
        except TimeoutError as exc:
            raise source_error(SOURCE_NAME, f"git {command} timed out") from exc
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0:
            raise source_error(SOURCE_NAME, f"git {command} exited with {process.returncode}")
        return output


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _split_tags(output: str) -> list[_Tag]:
    size = len(_Tag._fields)
    records = [fields for fields in batched(output.split("\0"), size) if len(fields) == size]
    return [_Tag(ref.lstrip("\n"), *rest) for ref, *rest in records]


def _to_marker(tag: _Tag) -> DeployMarker | None:
    try:
        message = _TagMessage.model_validate_json(tag.message)
    except ValidationError:
        log.warning("deploy_tag_skipped", ref=tag.ref, reason="malformed message")
        return None
    if not tag.commit.startswith(message.sha):
        log.warning("deploy_tag_skipped", ref=tag.ref, reason="sha is not the tagged commit")
        return None
    return DeployMarker(
        service=message.service,
        commit_sha=message.sha,
        previous_sha=message.previous_sha,
        deployed_at=message.deployed_at,
        image=message.image,
        message=tag.subject,
    )


def _cap(text: str) -> tuple[str, bool]:
    """Cut `text` to `MAX_DIFF_BYTES` UTF-8 bytes, mark included, without splitting a character."""
    encoded = text.encode()
    if len(encoded) <= MAX_DIFF_BYTES:
        return text, False
    room = MAX_DIFF_BYTES - len(TRUNCATION_MARK.encode())
    return encoded[:room].decode(errors="ignore") + TRUNCATION_MARK, True

"""The release history of ShopLite: what the agent's git tools read, so it says nothing about faults."""

import tarfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, PlainSerializer, ValidationError

from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.git_repo import GitRepo
from fault_injector.incident import format_utc

# Everything an image is built from, and nothing else. New files must be added here on purpose.
SOURCE_FILES = (".dockerignore", ".python-version", "pyproject.toml", "uv.lock")
SOURCE_PACKAGE = "src/shoplite"
BASELINE_MESSAGE = "release: baseline"
UPDATE_MESSAGE = "release: update services"
RELEASE_PREFIX = "release: "
BASELINE_DATE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TAG_PREFIX = "refs/tags/deploy/"


class DeployRecord(BaseModel):
    """One deploy; stored as the message of its tag."""

    model_config = ConfigDict(frozen=True)

    service: Service
    sha: str
    previous_sha: str | None
    deployed_at: Annotated[AwareDatetime, PlainSerializer(format_utc, return_type=str)]
    image: str


@dataclass(frozen=True)
class Commit:
    """A commit id with its subject line."""

    sha: str
    subject: str


def source_files(source: Path) -> dict[str, bytes]:
    """Return the allow-listed files of a ShopLite project with LF line endings."""
    package = sorted((source / SOURCE_PACKAGE).rglob("*.py"))
    paths = [*(source / name for name in SOURCE_FILES), *package]
    return {path.relative_to(source).as_posix(): path.read_bytes().replace(b"\r\n", b"\n") for path in paths}


class DeployRepo(GitRepo):
    """Commits are releases on `main`; annotated tags `deploy/<service>/<time>` are deploys."""

    def commits(self) -> list[Commit]:
        """Return the history of `main`, newest first."""
        lines = self.git("log", "--format=%H%x00%s", "main").splitlines()
        return [Commit(*line.split("\0", 1)) for line in lines]

    def head(self) -> str:
        """Return the newest commit id of `main`."""
        return self.git("rev-parse", "main").strip()

    def last_release(self) -> Commit:
        """Return the newest commit that took over the ShopLite source."""
        return next(commit for commit in self.commits() if commit.subject.startswith(RELEASE_PREFIX))

    def sync(self, source: Path, now: datetime) -> None:
        """Commit the ShopLite source, unless the newest release already has exactly these files."""
        if not self.exists():
            self.init()
        tree = self._write_tree(source)
        if not self.git("for-each-ref", "refs/heads/main"):
            commit = self.git("commit-tree", tree, "-m", BASELINE_MESSAGE, at=BASELINE_DATE)
        elif self.git("rev-parse", f"{self.last_release().sha}^{{tree}}").strip() == tree:
            return
        else:
            commit = self.git("commit-tree", tree, "-p", "main", "-m", UPDATE_MESSAGE, at=now)
        self.git("update-ref", "refs/heads/main", commit.strip())
        self.git("reset", "-q", "--hard")

    def _write_tree(self, source: Path) -> str:
        with TemporaryDirectory() as folder:
            staging, index = Path(folder) / "files", Path(folder) / "index"
            for name, content in source_files(source).items():
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            env = {"GIT_INDEX_FILE": str(index)}
            self.git("--work-tree", str(staging), "add", "-A", "-f", str(staging), extra_env=env)
            return self.git("write-tree", extra_env=env).strip()

    def commit_patch(self, patch: Path, message: str, at: datetime, announce: Callable[[str], None]) -> str:
        """Apply a patch to `main` and commit it; `announce` gets the id before `main` contains it."""
        self.git("reset", "-q", "--hard")
        self.git("apply", "--index", str(patch.resolve()))
        return self._commit(message, at, announce)

    def commit_files(self, contents: Mapping[str, str], message: str, at: datetime) -> str:
        """Replace some files on `main` and commit them; return the new commit id."""
        self.git("reset", "-q", "--hard")
        for name, content in contents.items():
            (self.path / name).write_text(content, encoding="utf-8", newline="\n")
        self.git("add", "--", *contents)
        return self._commit(message, at)

    def undo(self, sha: str, message: str, at: datetime, announce: Callable[[str], None]) -> str:
        """Commit the reverse of an earlier commit, without git's own message, which would name it."""
        self.git("reset", "-q", "--hard")
        self.git("revert", "--no-commit", sha)
        return self._commit(message, at, announce)

    def _commit(self, message: str, at: datetime, announce: Callable[[str], None] = lambda _sha: None) -> str:
        tree = self.git("write-tree").strip()
        sha = self.git("commit-tree", tree, "-p", "main", "-m", message, at=at).strip()
        announce(sha)
        self.git("update-ref", "refs/heads/main", sha)
        self.git("reset", "-q", "--hard")
        return sha

    def is_included(self, sha: str, later: str) -> bool:
        """True when the history of `later` contains `sha`."""
        return self.git("merge-base", sha, later).strip() == sha

    def tag_deploy(self, record: DeployRecord) -> None:
        """Mark a deploy with an annotated tag."""
        stamp = f"{record.deployed_at.astimezone(UTC):%Y%m%dT%H%M%SZ}"
        name = f"deploy/{record.service}/{stamp}"
        self.git("tag", "-a", name, "-m", record.model_dump_json(), record.sha, at=record.deployed_at)

    def deploys(self, service: Service) -> list[DeployRecord]:
        """Return the deploys of a service, newest first."""
        output = self.git("for-each-ref", "--format=%(contents)%00", f"{TAG_PREFIX}{service}/")
        try:
            records = [DeployRecord.model_validate_json(text) for text in output.split("\0") if text.strip()]
        except ValidationError as exc:
            raise InjectorError(f"the deploy repo has a malformed deploy tag of {service}") from exc
        return sorted(records, key=lambda record: record.deployed_at, reverse=True)

    def last_deploy(self, service: Service) -> DeployRecord | None:
        """Return what the service should be running, or None before its first deploy."""
        return next(iter(self.deploys(service)), None)

    def export(self, sha: str, folder: Path) -> None:
        """Write the files of a commit to `folder`, without any git data."""
        archive = folder.with_suffix(".tar")
        self.git("archive", "--format=tar", f"--output={archive}", sha)
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")

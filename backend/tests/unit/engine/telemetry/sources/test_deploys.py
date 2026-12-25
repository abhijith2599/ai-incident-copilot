"""Deploy markers and diffs, read from real git repositories built in a temporary folder."""

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from copilot.engine.telemetry.limits import MAX_DIFF_BYTES, TRUNCATION_MARK
from copilot.engine.telemetry.models import DeployMarker, TimeWindow
from copilot.engine.telemetry.sources import GitTagDeploySource, TelemetrySourceError

IDENTITY = ("-c", "user.name=dev", "-c", "user.email=dev@example.test")
SAFE = ("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "core.autocrlf=false")


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        command = ["git", *IDENTITY, *SAFE, *args]
        done = subprocess.run(  # noqa: S603  # fixed commands from this file
            command, cwd=self.path, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, content: str, message: str) -> str:
        (self.path / "pricing.py").write_text(content, encoding="utf-8", newline="\n")
        self.git("add", "pricing.py")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str, message: str, commit: str) -> None:
        self.git("tag", "-a", f"deploy/{name}", "-m", message, commit)

    def deploy(self, name: str, sha: str, previous: str | None, at: datetime) -> None:
        fields = {"service": "payments", "sha": sha, "previous_sha": previous, "image": "shoplite-payments:1"}
        self.tag(name, json.dumps({**fields, "deployed_at": at.isoformat()}), sha)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "deploy-repo")


async def test_deploys_reads_tags_and_filters_window(repo: Repo, window: TimeWindow) -> None:
    first = repo.commit("a = 1\n", "release: baseline")
    second = repo.commit("a = 2\n", "refactor rounding helper\n\nLonger body.")
    repo.deploy("payments/1", first, None, window.start - timedelta(hours=1))
    repo.deploy("payments/2", second, first, window.start + timedelta(minutes=5))
    assert await GitTagDeploySource(repo.path).deploys(window) == [
        DeployMarker(
            service="payments",
            commit_sha=second,
            previous_sha=first,
            deployed_at=window.start + timedelta(minutes=5),
            image="shoplite-payments:1",
            message="refactor rounding helper",
        )
    ]


async def test_deploys_are_ordered_by_time_and_end_is_exclusive(repo: Repo, window: TimeWindow) -> None:
    sha = repo.commit("a = 1\n", "release: baseline")
    repo.deploy("payments/a", sha, None, window.end - timedelta(seconds=1))
    repo.deploy("payments/b", sha, None, window.start)
    repo.deploy("payments/c", sha, None, window.end)
    found = await GitTagDeploySource(repo.path).deploys(window)
    assert [marker.deployed_at for marker in found] == [window.start, window.end - timedelta(seconds=1)]


async def test_deploys_repo_without_tags_is_empty(repo: Repo, window: TimeWindow) -> None:
    assert await GitTagDeploySource(repo.path).deploys(window) == []


async def test_deploys_skips_malformed_tag_message(repo: Repo, window: TimeWindow) -> None:
    good = repo.commit("a = 1\n", "release: baseline")
    at = window.start.isoformat()
    base = {"service": "payments", "sha": good, "image": "i", "deployed_at": at}
    repo.deploy("payments/good", good, None, window.start)
    repo.tag("payments/not-json", "password=hunter2", good)
    repo.tag("payments/naive", json.dumps({**base, "deployed_at": "2026-12-01T10:00:00"}), good)
    repo.tag("payments/option", json.dumps({**base, "previous_sha": "--output=pwned"}), good)
    repo.tag("payments/other-commit", json.dumps({**base, "sha": "f" * 40}), good)
    repo.git("tag", "deploy/payments/lightweight", good)
    with capture_logs() as logs:
        found = await GitTagDeploySource(repo.path).deploys(window)
    assert [marker.commit_sha for marker in found] == [good]
    assert {entry["ref"].rsplit("/", 1)[1] for entry in logs} == {
        "not-json",
        "naive",
        "option",
        "other-commit",
        "lightweight",
    }
    assert "hunter2" not in str(logs)


async def test_deploys_missing_repo_is_unavailable(tmp_path: Path, window: TimeWindow) -> None:
    with pytest.raises(TelemetrySourceError, match="deploys: cannot run git"):
        await GitTagDeploySource(tmp_path / "absent").deploys(window)


async def test_deploys_never_falls_back_to_an_enclosing_repo(repo: Repo, window: TimeWindow) -> None:
    sha = repo.commit("a = 1\n", "release: baseline")
    repo.deploy("payments/1", sha, None, window.start)
    nested = repo.path / "data" / "shoplite-deploy-repo"
    nested.mkdir(parents=True)
    with pytest.raises(TelemetrySourceError, match="git for-each-ref exited"):
        await GitTagDeploySource(nested).deploys(window)


async def test_deploys_timeout_is_unavailable(repo: Repo, window: TimeWindow) -> None:
    with pytest.raises(TelemetrySourceError, match="git for-each-ref timed out"):
        await GitTagDeploySource(repo.path, timeout_s=0).deploys(window)


async def test_deploys_diff_is_previous_to_sha(repo: Repo) -> None:
    first = repo.commit("total = round(amount, 2)\n", "one")
    second = repo.commit("total = int(amount)\n", "two")
    fetched = await GitTagDeploySource(repo.path).diff(first, second)
    assert "-total = round(amount, 2)\n+total = int(amount)" in fetched.items[0]
    assert not fetched.truncated


async def test_deploys_diff_is_capped_in_bytes(repo: Repo) -> None:
    first = repo.commit("", "one")
    second = repo.commit("price = '€€€'\n" * 10_000, "two")
    fetched = await GitTagDeploySource(repo.path).diff(first, second)
    size = len(fetched.items[0].encode())
    assert MAX_DIFF_BYTES - 3 <= size <= MAX_DIFF_BYTES
    assert fetched.items[0].endswith(TRUNCATION_MARK)
    assert "\ufffd" not in fetched.items[0]
    assert fetched.truncated


async def test_deploys_diff_ignores_external_diff_programs(repo: Repo) -> None:
    first = repo.commit("a = 1\n", "one")
    second = repo.commit("a = 2\n", "two")
    repo.git("config", "diff.external", "no-such-program")
    fetched = await GitTagDeploySource(repo.path).diff(first, second)
    assert "+a = 2" in fetched.items[0]


async def test_deploys_diff_of_unknown_commit_raises(repo: Repo) -> None:
    sha = repo.commit("a = 1\n", "one")
    with pytest.raises(TelemetrySourceError, match="git diff exited"):
        await GitTagDeploySource(repo.path).diff("0" * 39 + "1", sha)


@pytest.mark.parametrize("bad", ["--output=pwned", "HEAD", "abc1234\n", "abc1234; ls", "", "ABC1234"])
async def test_deploys_diff_accepts_only_hex_shas(repo: Repo, bad: str) -> None:
    sha = repo.commit("a = 1\n", "one")
    source = GitTagDeploySource(repo.path)
    with pytest.raises(ValueError, match="invalid commit sha"):
        await source.diff(bad, sha)
    with pytest.raises(ValueError, match="invalid commit sha"):
        await source.diff(sha, bad)
    assert not (repo.path / "pwned").exists()

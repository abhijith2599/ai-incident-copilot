import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fault_injector.deploy_repo import SOURCE_FILES, DeployRepo
from shop_control.constants import Service
from shop_control.deploy_log import DeployRecord
from tests.unit.conftest import SHOPLITE

AT = datetime(2026, 12, 25, 18, 0, 30, 123456, tzinfo=UTC)
# The baseline of `_tiny_source`. CI recomputes it on Linux, so it proves that both systems agree.
TINY_BASELINE = "59f420f9e3896929dfc98158a3925f92bb31d751"


def _tiny_source(folder: Path, newline: bytes = b"\n") -> Path:
    package = folder / "src/shoplite"
    package.mkdir(parents=True)
    for name in SOURCE_FILES:
        (folder / name).write_bytes(b"one" + newline + b"two" + newline)
    (package / "__init__.py").write_bytes(b'"""Shop."""' + newline)
    (package / "notes.txt").write_bytes(b"not part of a release")
    (folder / "README.md").write_bytes(b"not part of a release")
    return folder


def _record(service: Service, sha: str, at: datetime) -> DeployRecord:
    return DeployRecord(
        service=service, sha=sha, previous_sha=None, deployed_at=at, image=f"shoplite-{service}:1"
    )


@pytest.fixture
def repo(tmp_path: Path) -> DeployRepo:
    repo = DeployRepo(tmp_path / "repo")
    repo.sync(_tiny_source(tmp_path / "source"), AT)
    return repo


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_baseline_sha_is_the_same_on_every_machine(tmp_path: Path, newline: bytes) -> None:
    repo = DeployRepo(tmp_path / "repo")
    repo.sync(_tiny_source(tmp_path / "source", newline), AT)
    assert repo.commits()[0].sha == TINY_BASELINE


def test_only_allow_listed_files_are_released(repo: DeployRepo) -> None:
    names = repo.git("ls-tree", "-r", "--name-only", "main").split()
    assert names == sorted([*SOURCE_FILES, "src/shoplite/__init__.py"])


def test_the_users_git_config_has_no_influence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n name = Someone\n email = someone@corp.test\n[commit]\n gpgsign = true\n", "utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    repo = DeployRepo(tmp_path / "repo")
    repo.sync(_tiny_source(tmp_path / "source"), AT)
    assert repo.commits()[0].sha == TINY_BASELINE


def test_sync_commits_only_when_the_source_changed(repo: DeployRepo, tmp_path: Path) -> None:
    repo.commit_files({"uv.lock": "three\n"}, "ordinary change", AT)
    repo.sync(tmp_path / "source", AT)
    assert [commit.subject for commit in repo.commits()] == ["ordinary change", "release: baseline"]
    (tmp_path / "source/src/shoplite/__init__.py").write_text('"""New."""\n', encoding="utf-8")
    repo.sync(tmp_path / "source", AT)
    assert repo.commits()[0].subject == "release: update services"
    assert (repo.path / "src/shoplite/__init__.py").read_text("utf-8") == '"""New."""\n'


def test_deploy_tag_message_is_deploy_record_json(repo: DeployRepo) -> None:
    sha = repo.commits()[0].sha
    repo.tag_deploy(_record(Service.PAYMENTS, sha, AT))
    assert repo.git("tag").split() == ["deploy/payments/20261225T180030Z"]
    message = repo.git("for-each-ref", "--format=%(contents)", "refs/tags/deploy/")
    assert json.loads(message) == {
        "service": "payments",
        "sha": sha,
        "previous_sha": None,
        "deployed_at": "2026-12-25T18:00:30.123Z",
        "image": "shoplite-payments:1",
    }
    assert "+0000" in repo.git("for-each-ref", "--format=%(taggerdate:iso)", "refs/tags/deploy/")


def test_deploys_are_per_service_newest_first(repo: DeployRepo) -> None:
    sha = repo.commits()[0].sha
    for minutes in (5, 1, 9):
        repo.tag_deploy(_record(Service.PAYMENTS, sha, AT + timedelta(minutes=minutes)))
    repo.tag_deploy(_record(Service.ORDERS, sha, AT + timedelta(minutes=20)))
    assert [record.deployed_at.minute for record in repo.deploys(Service.PAYMENTS)] == [9, 5, 1]
    assert repo.last_deploy(Service.GATEWAY) is None


def test_undo_reverses_a_commit_under_the_given_message(repo: DeployRepo) -> None:
    first = repo.commit_files({"uv.lock": "a\n"}, "tidy lock", AT)
    repo.commit_files({".python-version": "b\n"}, "ordinary change", AT)
    announced: list[str] = []

    def announce(sha: str) -> None:
        assert repo.head() != sha
        announced.append(sha)

    undone_by = repo.undo(first, "tidy again", AT, announce)
    assert announced == [undone_by] == [repo.head()]
    assert repo.commits()[0].subject == "tidy again"
    assert (repo.path / "uv.lock").read_text("utf-8") == "one\ntwo\n"
    assert (repo.path / ".python-version").read_text("utf-8") == "b\n"
    assert first not in repo.git("log", "-1", "--format=%B")
    assert repo.git("status", "--porcelain") == ""


def test_shoplite_source_is_complete() -> None:
    assert not [name for name in SOURCE_FILES if not (SHOPLITE / name).is_file()]

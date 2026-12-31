"""The shop and the fake Docker behind it."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from shop_control import compose
from shop_control.compose import ComposeRunner
from shop_control.constants import TOKEN_VARIABLE
from shop_control.deploy_log import DeployLog
from shop_control.proxy import ProxyClient
from shop_control.shop import Shop
from shop_control.workspace import ControlDir
from tests.unit.fakes import FakeDocker

AT = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    monkeypatch.delenv(TOKEN_VARIABLE, raising=False)
    fake = FakeDocker()
    monkeypatch.setattr(compose, "run_docker", fake)
    return fake


def _commit(log: DeployLog, message: str) -> str:
    log.git("commit", "-q", "--allow-empty", "-m", message, at=AT)
    return log.git("rev-parse", "HEAD").strip()


@pytest.fixture
def commits(tmp_path: Path) -> tuple[str, str]:
    log = DeployLog(tmp_path / "repo")
    log.init()
    return _commit(log, "one"), _commit(log, "two")


@pytest.fixture
def shop(tmp_path: Path, commits: tuple[str, str]) -> Shop:
    control = ControlDir(tmp_path / "control", tmp_path / "runtime")
    runner = ComposeRunner(tmp_path, control.runtime_env)
    return Shop(control, runner, DeployLog(tmp_path / "repo"), ProxyClient())


def _image(sha: str) -> str:
    return f"shoplite-payments:{sha[:12]}"

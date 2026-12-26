import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from fault_injector import compose
from fault_injector.compose import ComposeRunner
from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.runtime_env import RuntimeEnv

GOOD = "redis://redis-upstream:16379/0"


class FakeDocker:
    """Answers `config`, `ps`, `inspect` and `up` for one inventory container."""

    def __init__(self) -> None:
        self.configured = {"REDIS_URL": "redis://bad:1/0", "DATABASE_URL": "postgresql://u:hunter2@db/x"}
        self.live = {"REDIS_URL": GOOD, "DATABASE_URL": "postgresql://u:hunter2@db/x", "PATH": "/bin"}
        self.ids = "abc\n"
        self.is_running = True
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], timeout_s: float = 0) -> str:
        self.calls.append(list(args))
        if args[0] == "ps":
            return self.ids
        if args[0] == "inspect":
            state = {"Running": self.is_running, "StartedAt": "2026-12-25T17:00:54.079474188Z"}
            env = [f"{key}={value}" for key, value in self.live.items()]
            return json.dumps(
                [{"State": state, "Config": {"Env": env, "Image": "shoplite-inventory:baseline"}}]
            )
        if "config" in args:
            service = {"environment": self.configured, "image": "shoplite-inventory:baseline"}
            return json.dumps({"services": {"inventory": service}})
        return ""


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(compose, "run_docker", fake)
    return fake


@pytest.fixture
def runner(tmp_path: Path) -> ComposeRunner:
    return ComposeRunner(tmp_path, RuntimeEnv(tmp_path / "demo.env"), [tmp_path / "own.env"])


def test_recreate_touches_only_the_named_service(
    docker: FakeDocker, runner: ComposeRunner, tmp_path: Path
) -> None:
    container = runner.recreate(Service.INVENTORY, changing={"REDIS_URL"})
    (up,) = [call for call in docker.calls if "up" in call]
    tail = up[up.index("up") :]
    assert tail[:3] == ["up", "-d", "--no-deps"]
    assert "--no-build" in tail
    assert tail[-1] == "inventory"
    files = [up[i + 1] for i, word in enumerate(up) if word == "--env-file"]
    assert files == [str(tmp_path / "own.env"), str(tmp_path / "demo.env")]
    assert container.started_at.isoformat() == "2026-12-25T17:00:54.079474+00:00"


def test_a_forced_recreate_replaces_an_unchanged_container(docker: FakeDocker, runner: ComposeRunner) -> None:
    docker.configured["REDIS_URL"] = GOOD
    runner.recreate(Service.INVENTORY, changing=(), force=True)
    (up,) = [call for call in docker.calls if "up" in call]
    assert "--force-recreate" in up
    assert up[-1] == "inventory"


def test_recreate_refuses_a_stack_started_with_other_settings(
    docker: FakeDocker, runner: ComposeRunner
) -> None:
    docker.live["DATABASE_URL"] = "postgresql://u:other@db/x"
    with pytest.raises(InjectorError, match="DATABASE_URL") as caught:
        runner.recreate(Service.INVENTORY, changing={"REDIS_URL"})
    assert "hunter2" not in str(caught.value)
    assert "other@" not in str(caught.value)
    assert not [call for call in docker.calls if "up" in call]


def test_outdated_compares_the_running_container(docker: FakeDocker, runner: ComposeRunner) -> None:
    assert runner.is_outdated(Service.INVENTORY, {"REDIS_URL"})
    docker.configured["REDIS_URL"] = GOOD
    assert not runner.is_outdated(Service.INVENTORY, {"REDIS_URL"})
    docker.is_running = False
    assert runner.is_outdated(Service.INVENTORY, {"REDIS_URL"})
    # An interrupted recreate can leave two containers, or none.
    docker.ids = "abc\ndef\n"
    assert runner.is_outdated(Service.INVENTORY, {"REDIS_URL"})


def test_shell_variables_cannot_override_the_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_INVENTORY_REDIS_URL", GOOD)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    monkeypatch.setenv("SHOPLITE_PG_PASSWORD", "kept")
    env = compose._child_env()
    assert "SHOPLITE_INVENTORY_REDIS_URL" not in env
    assert "COMPOSE_PROJECT_NAME" not in env
    assert "SHOPLITE_PG_PASSWORD" in env


def test_build_uses_the_shared_dockerfile_and_its_own_timeout(
    monkeypatch: pytest.MonkeyPatch, runner: ComposeRunner, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], float]] = []
    monkeypatch.setattr(compose, "run_docker", lambda args, timeout_s: calls.append((args, timeout_s)))
    runner.build_image(tmp_path / "context", Service.PAYMENTS, "shoplite-payments:abc")
    ((args, timeout_s),) = calls
    assert args[:3] == ["build", "-f", str(tmp_path / "infra/shoplite.Dockerfile")]
    assert args[3:] == [
        "--build-arg",
        "SERVICE=payments",
        "-t",
        "shoplite-payments:abc",
        str(tmp_path / "context"),
    ]
    assert timeout_s > compose.COMMAND_TIMEOUT_S

"""A temporary repository and a context made of fakes."""

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from fault_injector import cli
from fault_injector.compose import ComposeRunner
from fault_injector.constants import COMPOSE_FILE, RUNTIME_ENV_NAME, STATE_DIR
from fault_injector.faults.base import FaultContext
from fault_injector.injector import Workspace
from fault_injector.runtime_env import RuntimeEnv
from fault_injector.stack import Stack
from fault_injector.toxiproxy import ToxiproxyClient
from tests.unit.fakes import NOW, FakeCompose, FakeStack, FakeToxiproxy


@dataclass
class World:
    """A repository with its fakes, and the context a fault sees."""

    workspace: Workspace
    compose: FakeCompose
    toxiproxy: FakeToxiproxy
    stack: FakeStack
    ctx: FaultContext

    @property
    def root(self) -> Path:
        """The checkout."""
        return self.workspace.root

    def files(self) -> dict[str, str]:
        """Return every file of the repository with its content."""
        paths = (path for path in self.root.rglob("*") if path.is_file())
        return {path.relative_to(self.root).as_posix(): path.read_text("utf-8") for path in paths}

    def records(self) -> list[Path]:
        """Return the ground-truth files."""
        return sorted((self.root / "evals/ground_truth").glob("*"))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    (tmp_path / COMPOSE_FILE).parent.mkdir()
    (tmp_path / COMPOSE_FILE).write_text("name: copilot\n", encoding="utf-8")
    (tmp_path / "evals").mkdir()
    workspace = Workspace(tmp_path, tmp_path / STATE_DIR)
    runtime_env = RuntimeEnv(workspace.state_dir / RUNTIME_ENV_NAME)
    compose = FakeCompose(runtime_env)
    toxiproxy = FakeToxiproxy()
    stack = FakeStack(compose)
    ctx = FaultContext(
        compose=cast(ComposeRunner, compose),
        toxiproxy=cast(ToxiproxyClient, toxiproxy),
        runtime_env=runtime_env,
        stack=cast(Stack, stack),
        now=lambda: NOW,
    )
    monkeypatch.setattr(cli, "build_context", lambda _workspace, _env_files: ctx)
    monkeypatch.setattr(cli, "state_dir", lambda _root: workspace.state_dir)
    monkeypatch.chdir(tmp_path)
    return World(workspace, compose, toxiproxy, stack, ctx)

"""A temporary repository and a context made of fakes."""

import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest

from fault_injector import cli
from fault_injector.breaking import BreakingChanges
from fault_injector.compose import ComposeRunner
from fault_injector.constants import (
    BREAKING_CHANGES_NAME,
    COMPOSE_FILE,
    DEPLOY_REPO_DIR,
    RUNTIME_ENV_NAME,
    SHOPLITE_SOURCE,
    STATE_DIR,
)
from fault_injector.deploy_repo import DeployRepo, source_files
from fault_injector.deployer import Deployer
from fault_injector.faults.base import FaultContext
from fault_injector.injector import Workspace
from fault_injector.paths import find_repo_root
from fault_injector.releases import set_up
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
        paths = (p for p in self.root.rglob("*") if p.is_file() and "shoplite-deploy-repo" not in p.parts)
        return {path.relative_to(self.root).as_posix(): path.read_text("utf-8") for path in paths}

    def records(self) -> list[Path]:
        """Return the ground-truth files."""
        return sorted((self.root / "evals/ground_truth").glob("*"))


SHOPLITE = find_repo_root(Path(__file__).parent) / SHOPLITE_SOURCE


def make_world(root: Path) -> World:
    """Build a repository at `root`; it may already hold a release history."""
    (root / COMPOSE_FILE).parent.mkdir(exist_ok=True)
    (root / COMPOSE_FILE).write_text("name: copilot\n", encoding="utf-8")
    (root / "evals").mkdir(exist_ok=True)
    workspace = Workspace(root, root / STATE_DIR)
    runtime_env = RuntimeEnv(workspace.state_dir / RUNTIME_ENV_NAME)
    compose = FakeCompose(runtime_env)
    toxiproxy = FakeToxiproxy()
    stack = FakeStack(compose)
    real_compose = cast(ComposeRunner, compose)
    ctx = FaultContext(
        compose=real_compose,
        toxiproxy=cast(ToxiproxyClient, toxiproxy),
        runtime_env=runtime_env,
        stack=cast(Stack, stack),
        deployer=Deployer(DeployRepo(root / DEPLOY_REPO_DIR), real_compose, runtime_env, lambda: NOW),
        breaking=BreakingChanges(workspace.state_dir / BREAKING_CHANGES_NAME),
        now=lambda: NOW,
    )
    return World(workspace, compose, toxiproxy, stack, ctx)


def _connect(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setattr(cli, "build_context", lambda _workspace, _env_files: world.ctx)
    monkeypatch.setattr(cli, "state_dir", lambda _root: world.workspace.state_dir)
    monkeypatch.chdir(world.root)
    return world


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return _connect(make_world(tmp_path), monkeypatch)


@pytest.fixture(scope="session")
def set_up_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repository after `setup` with the real ShopLite source; copied, because `setup` takes seconds."""
    world = make_world(tmp_path_factory.mktemp("shop"))
    for name, content in source_files(SHOPLITE).items():
        target = world.root / SHOPLITE_SOURCE / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    set_up(world.workspace, world.ctx)
    return world.root


@pytest.fixture
def shop(set_up_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """The world after `setup`."""
    shutil.copytree(set_up_root, tmp_path, dirs_exist_ok=True)
    world = make_world(tmp_path)
    world.compose.built = [settings["image"] for settings in world.compose.live.values()]
    world.compose.next_start += timedelta(minutes=1)
    return _connect(world, monkeypatch)

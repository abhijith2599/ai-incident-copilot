import os
import subprocess
from pathlib import Path

import pytest

from copilot.core.paths import main_checkout, protected_paths
from scripts.check_image_contents import find_image_leaks
from scripts.check_no_ground_truth_mounts import exposes_protected_path

IDENTITY = ("-c", "user.name=dev", "-c", "user.email=dev@example.test", "-c", "commit.gpgsign=false")


def _git(folder: Path, *args: str) -> None:
    # Inside a git hook, GIT_DIR would point these commands at the project's own repository.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}  # noqa: TID251 - test only
    command = ["git", "-C", str(folder), *IDENTITY, *args]
    subprocess.run(command, check=True, capture_output=True, env=env)  # noqa: S603  # fixed commands from this file


@pytest.fixture
def worktrees(tmp_path: Path) -> tuple[Path, Path]:
    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "start")
    _git(main, "worktree", "add", "-q", str(linked))
    return main, linked


def test_linked_worktree_resolves_to_the_main_checkout(worktrees: tuple[Path, Path]) -> None:
    main, linked = worktrees
    assert main_checkout(main) == main
    assert main_checkout(linked).samefile(main)


def test_folder_without_git_is_its_own_checkout(tmp_path: Path) -> None:
    assert main_checkout(tmp_path) == tmp_path
    (tmp_path / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    assert main_checkout(tmp_path) == tmp_path


def test_protected_paths_cover_both_checkouts(worktrees: tuple[Path, Path]) -> None:
    main, linked = worktrees
    paths = [path for _, path in protected_paths(linked, "evals")]
    assert paths == [(linked / "evals").resolve(), (main / "evals").resolve()]


def test_guards_run_in_a_worktree_see_the_shared_fault_state(worktrees: tuple[Path, Path]) -> None:
    _, linked = worktrees
    infra = linked / "infra"
    infra.mkdir()
    source = "../../main/data/shoplite-runtime"
    assert exposes_protected_path(source, infra, linked) == "exposes data/shoplite-runtime"
    (infra / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    build = f"context: {source}, dockerfile: ../../../linked/infra/Dockerfile"
    compose = f"services: {{web: {{build: {{{build}}}}}}}\n"
    (infra / "compose.yaml").write_text(compose, encoding="utf-8")
    assert any("lies inside data/shoplite-runtime" in finding for finding in find_image_leaks(linked))

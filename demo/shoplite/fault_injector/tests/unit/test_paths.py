import os
import subprocess
from pathlib import Path

import pytest

from fault_injector.errors import InjectorError
from fault_injector.paths import state_dir
from shop_control.paths import main_checkout

IDENTITY = ("-c", "user.name=dev", "-c", "user.email=dev@example.test", "-c", "commit.gpgsign=false")


def _git(folder: Path, *args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = ["git", "-C", str(folder), *IDENTITY, *args]
    subprocess.run(command, check=True, capture_output=True, env=env)  # noqa: S603 - fixed commands from this file


def test_every_worktree_shares_the_state_of_the_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "start")
    _git(main, "worktree", "add", "-q", str(linked))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert main_checkout(main).samefile(main)
    assert main_checkout(linked).samefile(main)
    assert state_dir(linked) == state_dir(main)


def test_folder_outside_git_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(InjectorError):
        main_checkout(tmp_path)

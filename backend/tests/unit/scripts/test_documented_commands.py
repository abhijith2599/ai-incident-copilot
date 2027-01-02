"""The commands of the setup guide start as they are written there. An import in a test hides a wrong path."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
GUIDE = (REPO_ROOT / "docs" / "setup-windows.md").read_text(encoding="utf-8")
COMMANDS = sorted(set(re.findall(r"--directory backend python ((?:-m scripts\.|scripts/)[\w.]+)", GUIDE)))


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_of_the_guide_starts(command: str) -> None:
    if "check_infra_configs" in command:
        pytest.skip("it has no help and starts Docker; CI runs it")
    done = subprocess.run(  # noqa: S603  our own scripts
        [sys.executable, *command.split(), "--help"],
        cwd=REPO_ROOT / "backend",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr


def test_the_guide_names_the_commands_of_the_first_start() -> None:
    assert {"-m scripts.setup_database_logins", "-m scripts.create_webhook_token"} <= set(COMMANDS)

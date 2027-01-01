"""The process around the worker: its health check, its signals and its exit codes."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from copilot.core.config import get_settings
from copilot.worker import __main__ as process
from copilot.worker.constants import STALE_AFTER_S
from copilot.worker.liveness import beat

SCRIPT = """
import asyncio
from copilot.worker.stopping import stop_signals

async def main():
    with stop_signals() as stop:
        print("ready", flush=True)
        await stop.wait()
    print("cleaned up", flush=True)

asyncio.run(main())
"""


def test_the_check_wants_a_recent_beat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "alive"
    monkeypatch.setenv("WORKER_ALIVE_FILE", str(file))
    get_settings.cache_clear()

    assert process.main(["--check"]) == 1
    beat(file)
    assert process.main(["--check"]) == 0
    old = time.time() - STALE_AFTER_S - 1
    os.utime(file, (old, old))
    assert process.main(["--check"]) == 1


def test_a_worker_that_cannot_start_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://copilot_worker:hidden-word@127.0.0.1:1/copilot")
    get_settings.cache_clear()

    assert process.main([]) == 1

    shown = capsys.readouterr()
    assert "database_lost" in shown.out
    assert "hidden-word" not in shown.out + shown.err


def test_a_signal_ends_the_process_cleanly() -> None:
    on_windows = sys.platform == "win32"
    # A group of its own, or the signal would reach the tests as well.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    child = subprocess.Popen(  # noqa: S603  our own script
        [sys.executable, "-c", SCRIPT], stdout=subprocess.PIPE, text=True, creationflags=flags
    )
    assert child.stdout is not None
    assert child.stdout.readline().strip() == "ready"

    child.send_signal(signal.CTRL_BREAK_EVENT if on_windows else signal.SIGTERM)

    out, _ = child.communicate(timeout=30)
    assert (child.returncode, out.strip()) == (0, "cleaned up")

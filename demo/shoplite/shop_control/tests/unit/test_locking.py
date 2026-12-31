import os
import subprocess
import sys
from pathlib import Path

import pytest

import shop_control
from shop_control.errors import BusyError
from shop_control.locking import exclusive_lock

HOLDER = """
import sys, time
from pathlib import Path
from shop_control.locking import exclusive_lock
with exclusive_lock(Path(sys.argv[1])):
    print("held", flush=True)
    time.sleep(60)
"""


def test_lock_can_be_taken_again_after_release(tmp_path: Path) -> None:
    lock = tmp_path / "state" / "lock"
    busy = pytest.raises(BusyError, match="another change to the shop")
    with exclusive_lock(lock), busy, exclusive_lock(lock):
        pass
    with exclusive_lock(lock):
        pass


def test_lock_ends_with_the_process_that_held_it(tmp_path: Path) -> None:
    lock = tmp_path / "lock"
    # On Windows a virtual environment's python.exe starts the real one, which would survive the kill.
    python = getattr(sys, "_base_executable", sys.executable)
    env = {**os.environ, "PYTHONPATH": str(Path(shop_control.__file__).parents[1])}
    command = [python, "-c", HOLDER, str(lock)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env=env) as holder:  # noqa: S603 - this interpreter
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(BusyError), exclusive_lock(lock):
            pass
        holder.kill()
    with exclusive_lock(lock):
        pass

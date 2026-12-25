import os
import sys
import time
from pathlib import Path

import pytest

from fault_injector.errors import InjectorError
from fault_injector.processes import run

# Like docker and its compose plugin: a parent waiting for a child that does the work.
PARENT = """
import subprocess, sys
subprocess.run([sys.executable, "-c", sys.argv[1], sys.argv[2]])
"""
CHILD = """
import sys, time
while True:
    open(sys.argv[1], "a").write("x")
    time.sleep(0.05)
"""


def test_timeout_kills_the_whole_process_tree(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    with pytest.raises(InjectorError, match="did not finish"):
        run([sys.executable, "-c", PARENT, CHILD, str(beat)], os.environ, timeout_s=3)
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_failure_reports_the_error_output() -> None:
    with pytest.raises(InjectorError, match="no such thing"):
        run([sys.executable, "-c", "import sys; sys.exit('no such thing')"], os.environ, timeout_s=30)


def test_missing_program_is_reported() -> None:
    with pytest.raises(InjectorError, match="did not finish"):
        run(["no-such-program-here"], os.environ, timeout_s=5)

"""Running git and docker so that nothing outlives a timeout."""

import os
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from fault_injector.errors import InjectorError

STDERR_TAIL = 500
KILL_TIMEOUT_S = 15

# A separate process group keeps Ctrl+C in the console away from the child, and lets a whole tree be killed.
if sys.platform == "win32":
    NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP

    def _kill_tree(process: subprocess.Popen[str]) -> None:
        # Terminating docker.exe alone would leave its compose plugin running.
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        command = [str(taskkill), "/T", "/F", "/PID", str(process.pid)]
        subprocess.run(command, capture_output=True, timeout=KILL_TIMEOUT_S, check=False)  # noqa: S603 - fixed program
else:
    NEW_GROUP = 0

    def _kill_tree(process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return


def _communicate(process: subprocess.Popen[str], timeout_s: float) -> tuple[str, str]:
    try:
        return process.communicate(timeout=timeout_s)
    except BaseException:  # Ctrl+C included
        _kill_tree(process)
        process.communicate(timeout=KILL_TIMEOUT_S)
        raise


def run(args: Sequence[str], env: Mapping[str, str], timeout_s: float, cwd: Path | None = None) -> str:
    """Run a command to completion and return its output; on a timeout its whole process tree is killed."""
    name = " ".join(args[:2])
    try:
        process = subprocess.Popen(  # noqa: S603 - programs and arguments are built in this package, no shell
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            env=dict(env),
            cwd=cwd,
            creationflags=NEW_GROUP,
            start_new_session=sys.platform != "win32",
        )
        output, errors = _communicate(process, timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InjectorError(f"{name} did not finish: {type(exc).__name__}") from exc
    if process.returncode != 0:
        raise InjectorError(f"{name} failed: {(errors.strip() or output.strip())[-STDERR_TAIL:]}")
    return output

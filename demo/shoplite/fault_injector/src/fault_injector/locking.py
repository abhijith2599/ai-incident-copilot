"""One injector run at a time on this machine, whichever checkout it is started from."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from fault_injector.errors import BusyError

if sys.platform == "win32":
    import msvcrt

    def _try_lock(file: IO[bytes]) -> None:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _try_lock(file: IO[bytes]) -> None:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold the lock for the block. The system releases it when the process ends, however it ends.

    Raises:
        BusyError: another run holds it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as file:
        file.seek(0)  # Windows locks the byte at the current position
        try:
            _try_lock(file)
        except OSError as exc:
            raise BusyError("another inject or clear is running") from exc
        yield

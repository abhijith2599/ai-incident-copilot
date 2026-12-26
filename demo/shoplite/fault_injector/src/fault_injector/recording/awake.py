"""Keeping a Windows laptop from going to sleep in the middle of a night of recordings."""

import ctypes
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

ES_CONTINUOUS: Final = 0x80000000
ES_SYSTEM_REQUIRED: Final = 0x00000001


def _request(flags: int) -> None:
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(flags)


@contextmanager
def stay_awake() -> Iterator[None]:
    """Hold a keep-awake request for the block; Windows drops it by itself when the process ends."""
    _request(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        _request(ES_CONTINUOUS)

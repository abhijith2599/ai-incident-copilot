"""Turns the signals that end a process into an event, in a container and on Windows."""

import asyncio
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

# Docker sends SIGTERM. Windows has no such thing between processes: there it is Ctrl+C or Ctrl+Break.
_NAMES: Final = ("SIGTERM", "SIGINT", "SIGBREAK")


@contextmanager
def stop_signals() -> Iterator[asyncio.Event]:
    """An event that is set by the first of these signals; the ones after it change nothing."""
    loop, stop = asyncio.get_running_loop(), asyncio.Event()
    # Not `add_signal_handler`, which Windows does not have.
    found = [getattr(signal, name) for name in _NAMES if hasattr(signal, name)]
    before = {
        number: signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set)) for number in found
    }
    try:
        yield stop
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)

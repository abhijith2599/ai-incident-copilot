"""Finishing a critical step before reacting to Ctrl+C."""

import signal
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType

if sys.platform == "win32":
    HANDLED = (signal.SIGINT, signal.SIGTERM, signal.SIGBREAK)
else:
    HANDLED = (signal.SIGINT, signal.SIGTERM)


def interrupt_on_terminate() -> None:
    """Treat a polite termination (and Ctrl+Break) like Ctrl+C, so an injection is rolled back."""
    for number in HANDLED:
        signal.signal(number, signal.default_int_handler)


@contextmanager
def hold_interrupts() -> Iterator[None]:
    """Delay interrupts until the block ends, then hand the first one to the previous handler.

    Killing `docker compose` halfway leaves its plugin process running, which would race with the rollback.
    """
    # Only the main thread receives signals, and only it may set handlers.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    received: list[tuple[int, FrameType | None]] = []
    previous = {number: signal.getsignal(number) for number in HANDLED}
    for number in HANDLED:
        signal.signal(number, lambda signum, frame: received.append((signum, frame)))
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if received:
        signum, frame = received[0]
        handler = previous[signal.Signals(signum)]
        if callable(handler):
            handler(signum, frame)

"""Ctrl+C for commands that must still write down how they ended."""

import asyncio
import signal
from collections.abc import Coroutine
from typing import Any


def run_until_done(work: Coroutine[Any, Any, int]) -> int:
    """`asyncio.run` in which every Ctrl+C cancels `work`, however often it is pressed.

    Normally the second one stops the event loop at once, and with it the write that stores the end of a run.
    That write has a time limit of its own.

    Raises:
        asyncio.CancelledError: It was interrupted and has finished cleaning up.
    """
    return asyncio.run(_cancelled_by_interrupts(work))


async def _cancelled_by_interrupts(work: Coroutine[Any, Any, int]) -> int:
    loop, task = asyncio.get_running_loop(), asyncio.create_task(work)
    # Not `add_signal_handler`, which Windows does not have.
    before = signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(task.cancel))
    try:
        return await task
    finally:
        signal.signal(signal.SIGINT, before)

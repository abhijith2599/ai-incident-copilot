"""Start the worker, or check one that runs beside this process.

Exit codes: 0 stopped by a signal, or alive; 1 it could not start or failed, or is not alive.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence

from copilot.core.config import Settings, get_settings
from copilot.core.errors import AppError
from copilot.core.logging import configure_logging, get_logger
from copilot.worker.liveness import is_alive
from copilot.worker.stopping import stop_signals
from copilot.worker.wiring import open_worker

log = get_logger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run until a signal; return the process exit code."""
    parser = argparse.ArgumentParser(prog="python -m copilot.worker", description=__doc__)
    parser.add_argument("--check", action="store_true", help="only say whether the worker is alive")
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.check:
        return 0 if is_alive(settings.worker_alive_file) else 1
    configure_logging(settings, "worker")
    try:
        asyncio.run(_serve(settings))
    except AppError as error:
        log.error("worker_not_started", code=error.code, reason=error.detail)
        return 1
    except Exception as error:  # its text can hold anything, so only its kind is shown
        log.error("worker_failed", error=type(error).__name__)
        return 1
    return 0


async def _serve(settings: Settings) -> None:
    with stop_signals() as stop:
        async with open_worker(settings) as worker:
            log.info("worker_started", runs_enabled=settings.runs_enabled)
            await worker.run(stop)
    log.info("worker_stopped")


if __name__ == "__main__":
    sys.exit(main())

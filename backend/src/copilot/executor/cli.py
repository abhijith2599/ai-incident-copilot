"""The command `copilot-executor`: carries out the actions that a person approved.

Start it on the host, beside Docker, and leave it open; Ctrl+C switches it off. While it is off, nothing is
changed and approvals run out after 15 minutes. Exit codes: 0 stopped; 1 not started, or stopped by an error;
2 bad arguments. Everything is written to stderr, the answer of --dry-run to stdout.
"""

import argparse
import asyncio
import signal
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from copilot.commands.terminal import harmless, line
from copilot.core.config import BACKEND_ROOT
from copilot.core.errors import AppError
from copilot.core.logging import configure_logging, get_logger
from copilot.executor.messages import ExecutorMessages
from copilot.executor.settings import ExecutorSettings
from copilot.executor.shop import DockerShop
from copilot.executor.wiring import connected

EXIT_FAILED: Final = 1
# Ctrl+C, a polite termination and, on Windows, Ctrl+Break.
_SIGNALS: Final = [
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)
]
log = get_logger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run until it is stopped; return the process exit code."""
    args = build_parser().parse_args(argv)
    try:
        settings = ExecutorSettings()
    except ValidationError as error:
        names = sorted({str(item["loc"][0]).upper() for item in error.errors(include_input=False)})
        _tell(ExecutorMessages.BAD_SETTINGS.format(names=", ".join(names)))
        return EXIT_FAILED
    configure_logging(settings, "executor", stream=sys.stderr)
    try:
        asyncio.run(_run(settings, args))
    except AppError as error:
        _tell(error.detail)
        return EXIT_FAILED
    except Exception as error:  # its text can hold anything, so only its kind is shown
        log.error("executor_failed", error=type(error).__name__)
        _tell(ExecutorMessages.UNEXPECTED.format(error=type(error).__name__))
        return EXIT_FAILED
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        prog="copilot-executor", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be done with the oldest approved action, change and store nothing, and end",
    )
    parser.add_argument(
        "--env-file",
        action="append",
        type=Path,
        default=[],
        help="env file the shop was started with, if any; repeatable",
    )
    return parser


async def _run(settings: ExecutorSettings, args: argparse.Namespace) -> None:
    shop = DockerShop.connect(BACKEND_ROOT.parent, [path.resolve() for path in args.env_file])
    async with connected(settings, shop) as parts:
        if args.dry_run:
            sys.stdout.write(f"{harmless(await parts.preview())}\n")
            return
        stop = asyncio.Event()
        with shop.only_one(), stop_on_signals(stop):
            _tell(ExecutorMessages.STARTED)
            await parts.executor().run(stop)
    _tell(ExecutorMessages.STOPPED)


@contextmanager
def stop_on_signals(stop: asyncio.Event) -> Iterator[None]:
    """Set `stop` on every Ctrl+C. Nothing is cancelled: an action goes on to its end."""
    loop = asyncio.get_running_loop()

    def ask() -> None:
        if not stop.is_set():
            _tell(ExecutorMessages.STOPPING)
        stop.set()

    # Not `add_signal_handler`, which Windows does not have.
    before = {number: signal.signal(number, lambda *_: loop.call_soon_threadsafe(ask)) for number in _SIGNALS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _tell(text: str) -> None:
    sys.stderr.write(f"{line(text)}\n")
    sys.stderr.flush()


if __name__ == "__main__":
    sys.exit(main())

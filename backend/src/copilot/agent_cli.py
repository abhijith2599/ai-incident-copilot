"""The command `copilot`: run the agent on a recorded incident, keep a run as a file, repeat it offline.

Exit codes: 0 diagnosed, recorded or replayed the same; 1 something is missing or failed, or the replay
differs; 2 bad arguments; 3 no diagnosis (not enough evidence, or no usable answer); 4 deferred, start it
again later; 130 interrupted. Reports go to stdout, everything else to stderr.
"""

import argparse
import asyncio
import io
import re
import sys
from collections.abc import Coroutine, Sequence
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from copilot.commands.messages import CommandMessages
from copilot.commands.record import record_run
from copilot.commands.replay import replay_file
from copilot.commands.report_text import report_text
from copilot.commands.run import run_incident
from copilot.commands.terminal import harmless, line
from copilot.core.config import Settings, get_settings, offline_settings
from copilot.core.errors import AppError
from copilot.core.logging import configure_logging, get_logger
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.errors import RunNotStoredError, RunTimeoutError
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.telemetry.limits import INCIDENT_ID_PATTERN

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_NO_DIAGNOSIS: Final = 3
EXIT_DEFERRED: Final = 4
EXIT_INTERRUPTED: Final = 130
_NEEDS_A_PERSON: Final = frozenset(
    {
        DeferReason.KEY_MISSING,
        DeferReason.LIMITS_UNKNOWN,
        DeferReason.REQUEST_REFUSED,
        DeferReason.REQUEST_TOO_LARGE,
    }
)
log = get_logger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; return the process exit code."""
    args = build_parser().parse_args(argv)
    _print_everything()
    settings = offline_settings() if args.command == "replay" else get_settings()
    configure_logging(settings, "agent", stream=sys.stderr)
    try:
        return asyncio.run(_command(args, settings))
    except AppError as error:
        _tell(error.detail)
    except KeyboardInterrupt:
        _tell(CommandMessages.INTERRUPTED)
        return EXIT_INTERRUPTED
    except Exception as error:  # its text can hold anything, so only its kind is shown
        log.error("command_failed", error=type(error).__name__)
        _tell(CommandMessages.UNEXPECTED.format(error=type(error).__name__))
    return EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        prog="copilot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="diagnose the alert of a recorded incident")
    run.add_argument("--snapshot", required=True, type=_incident_id, metavar="INCIDENT_ID")
    models = run.add_mutually_exclusive_group()
    models.add_argument("--pinned", action="store_true", help="one model only, for runs that are compared")
    models.add_argument(
        "--failover", action="store_false", dest="pinned", help="use the next model if one is busy (default)"
    )
    replay = commands.add_parser("replay", help="repeat a recorded run offline and compare the report")
    replay.add_argument("file", type=Path)
    record = commands.add_parser("record", help="write a stored run to a file for `replay`")
    record.add_argument("run_id", type=UUID)
    record.add_argument("file", type=Path)
    return parser


def _command(args: argparse.Namespace, settings: Settings) -> Coroutine[Any, Any, int]:
    if args.command == "run":
        return _run(settings, args.snapshot, pinned=args.pinned)
    if args.command == "replay":
        return _replay(settings, args.file)
    return _record(settings, args.run_id, args.file)


async def _run(settings: Settings, incident_id: str, *, pinned: bool) -> int:
    try:
        run, report = await run_incident(settings, incident_id, pinned=pinned)
    except (LlmDeferredError, RunTimeoutError) as error:
        _tell(_deferred(error))
        return EXIT_DEFERRED
    except RunNotStoredError as error:
        _show(report_text(error.report))
        _tell(CommandMessages.NOT_STORED.format(run=error.run_id))
        return EXIT_FAILED
    _show(report_text(report))
    _tell(CommandMessages.STORED.format(run=run.run_id))
    _tell(CommandMessages.RECORD.format(run=run.run_id))
    return EXIT_OK if report.status is RunStatus.DIAGNOSED else EXIT_NO_DIAGNOSIS


async def _replay(settings: Settings, path: Path) -> int:
    replayed = await replay_file(settings, path)
    _show(report_text(replayed.report))
    if not replayed.differences:
        _tell(CommandMessages.SAME.format(calls=replayed.calls))
        return EXIT_OK
    _tell(CommandMessages.DIFFERENT)
    for difference in replayed.differences:
        _tell(f"- {difference}")
    return EXIT_FAILED


async def _record(settings: Settings, run_id: UUID, path: Path) -> int:
    calls = await record_run(settings, run_id, path)
    _tell(CommandMessages.RECORDED.format(calls=calls, file=path))
    return EXIT_OK


def _deferred(error: LlmDeferredError | RunTimeoutError) -> str:
    if isinstance(error, RunTimeoutError):
        return CommandMessages.DEFERRED.format(reason=error.code, when=CommandMessages.RETRY_LATER)
    when = CommandMessages.RETRY_LATER
    if error.retry_at:
        when = CommandMessages.RETRY_AT.format(at=f"{error.retry_at:%Y-%m-%d %H:%M:%S}")
    elif error.reason in _NEEDS_A_PERSON:
        when = CommandMessages.RETRY_USELESS
    return CommandMessages.DEFERRED.format(reason=error.reason.value, when=when)


def _incident_id(value: str) -> str:
    if not re.fullmatch(INCIDENT_ID_PATTERN, value):
        raise argparse.ArgumentTypeError(f"not an incident id: {harmless(value)!r}")
    return value


def _print_everything() -> None:
    """A Windows terminal often cannot encode every character; it shall show its code instead of failing."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


def _show(text: str) -> None:
    sys.stdout.write(f"{text}\n")
    sys.stdout.flush()


def _tell(text: str) -> None:
    sys.stderr.write(f"{line(text)}\n")


if __name__ == "__main__":
    sys.exit(main())

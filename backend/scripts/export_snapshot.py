"""Export the live telemetry around one incident into a snapshot directory.

Run it while the alert is still firing: Alertmanager stops listing an alert once it resolves, and the snapshot
is centred on the start of the first gateway alert. Only the four telemetry APIs and the deploy repo are read.

Exit codes: 0 snapshot written (a failed source is reported as `unavailable`), 1 nothing written, 2 bad
arguments, including --started-at while a gateway alert is firing.
"""

import argparse
import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
from pydantic import ValidationError

from copilot.core.config import BACKEND_ROOT, Settings, get_settings
from copilot.core.errors import AppError
from copilot.core.logging import configure_logging
from copilot.engine.telemetry.snapshot.errors import StartConflictError
from copilot.engine.telemetry.snapshot.exporter import (
    DEFAULT_WINDOW_MINUTES,
    ExportRequest,
    export_snapshot,
)
from copilot.engine.telemetry.snapshot.format import SOURCE_FILES, SOURCES, SnapshotLayout, read_manifest
from copilot.engine.telemetry.sources import TelemetrySources

PROCESS_NAME: Final = "export-snapshot"
GIT_TIMEOUT_S: Final = 10
EXPORT_TIMEOUT_S: Final = 60.0  # an export reads an hour of data; the default suits small interactive queries
EXIT_FAILED: Final = 1
EXIT_BAD_ARGUMENTS: Final = 2


def parse_utc(text: str) -> datetime:
    """Parse an ISO 8601 time that states UTC itself; a naive or local time would shift the window."""
    try:
        value = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{text!r} is not an ISO 8601 time") from exc
    if value.utcoffset() != timedelta(0):
        raise argparse.ArgumentTypeError(f"{text!r} must be in UTC, for example 2026-12-28T10:15:00.000Z")
    return value


def build_parser() -> argparse.ArgumentParser:
    """The command line of the exporter."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--incident-id", required=True, help="id printed by the fault injector")
    parser.add_argument(
        "--since",
        type=parse_utc,
        help="ignore gateway alerts that started before this time (the injector's started_at, in UTC); "
        "only a filter, never stored; default: the hour in the incident id",
    )
    parser.add_argument(
        "--started-at",
        type=parse_utc,
        help="only when no gateway alert fired: time of the first visible symptom, ISO 8601 in UTC; it is "
        "stored in the snapshot, so never pass the injector's time",
    )
    parser.add_argument(
        "--window-minutes",
        type=int,
        default=DEFAULT_WINDOW_MINUTES,
        help="minutes either side of the start (default %(default)s); the end is clipped to now",
    )
    parser.add_argument(
        "--wait-after-alert",
        type=int,
        default=0,
        metavar="SECONDS",
        help="read metrics, logs, spans and deploys no earlier than this long after the start (default 0)",
    )
    parser.add_argument(
        "--require-all", action="store_true", help="write nothing and exit 1 if any source is unavailable"
    )
    parser.add_argument("--out", type=Path, help="parent directory (default: the SNAPSHOT_DIR setting)")
    return parser


def parse_request(argv: list[str], settings: Settings, now: datetime) -> ExportRequest:
    """Turn the arguments into a request; exit with code 2 when they are invalid."""
    parser = build_parser()
    args = parser.parse_args(argv)
    for option, value in (("--since", args.since), ("--started-at", args.started_at)):
        if value is not None and value >= now:
            parser.error(f"{option} is in the future")
    try:
        return ExportRequest(
            incident_id=args.incident_id,
            since=args.since,
            started_at=args.started_at,
            window_minutes=args.window_minutes,
            wait_after_alert_s=args.wait_after_alert,
            require_all=args.require_all,
            out_dir=args.out or settings.snapshot_dir,
            exporter_commit=current_commit(),
        )
    except ValidationError as exc:
        parser.error("; ".join(f"{error['loc'][0]}: {error['msg']}" for error in exc.errors()))


def current_commit() -> str | None:
    """Commit of this checkout, `-dirty` when it has local changes; None outside a git checkout."""
    command = ["git", "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"]
    try:
        done = subprocess.run(  # noqa: S603  # fixed command
            command, cwd=BACKEND_ROOT, capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def summarise(layout: SnapshotLayout) -> str:
    """One line with the rows of every source, or `unavailable`."""
    manifest = read_manifest(layout)
    counts = [
        f"{source}={manifest.files[SOURCE_FILES[source]].rows}"
        if manifest.sources[source] == "ok"
        else f"{source}=unavailable"
        for source in SOURCES
    ]
    return f"snapshot written: {layout.root} ({' '.join(counts)})"


async def run_export(request: ExportRequest, settings: Settings) -> SnapshotLayout:
    """Export through one HTTP client shared by every source."""
    async with httpx.AsyncClient(timeout=max(settings.telemetry_timeout_s, EXPORT_TIMEOUT_S)) as client:
        return await export_snapshot(request, TelemetrySources.from_settings(settings, client))


def main(argv: list[str]) -> int:
    """Run the export from the command line; return the process exit code."""
    settings = get_settings()
    request = parse_request(argv, settings, datetime.now(UTC))
    configure_logging(settings, PROCESS_NAME)  # before any request, or httpx logs the URLs
    try:
        layout = asyncio.run(run_export(request, settings))
        print(summarise(layout))
    except (AppError, OSError) as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return EXIT_BAD_ARGUMENTS if isinstance(exc, StartConflictError) else EXIT_FAILED
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

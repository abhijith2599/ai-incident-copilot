"""Export the live telemetry around one incident into a snapshot directory.

Run it while the alert is still firing: Alertmanager stops listing an alert once it resolves, so a later
export has no alert. Only the four telemetry APIs and the deploy repo are read.

Exit codes: 0 snapshot written (a failed source is reported as `unavailable`), 1 nothing written (every source
failed, the snapshot exists or it would leak), 2 bad arguments.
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
from copilot.engine.telemetry.snapshot.exporter import (
    DEFAULT_WINDOW_MINUTES,
    ExportRequest,
    export_snapshot,
    export_window,
)
from copilot.engine.telemetry.snapshot.format import SOURCE_FILES, SOURCES, SnapshotLayout, read_manifest
from copilot.engine.telemetry.sources import TelemetrySources

PROCESS_NAME: Final = "export-snapshot"
GIT_TIMEOUT_S: Final = 10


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
    parser.add_argument("--started-at", required=True, type=parse_utc, help="incident start, ISO 8601 in UTC")
    parser.add_argument(
        "--window-minutes",
        type=int,
        default=DEFAULT_WINDOW_MINUTES,
        help="minutes either side of the start (default %(default)s); the end is clipped to now",
    )
    parser.add_argument("--out", type=Path, help="parent directory (default: the SNAPSHOT_DIR setting)")
    return parser


def parse_request(argv: list[str], settings: Settings, now: datetime) -> ExportRequest:
    """Turn the arguments into a request; exit with code 2 when they are invalid."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        request = ExportRequest(
            incident_id=args.incident_id,
            started_at=args.started_at,
            window_minutes=args.window_minutes,
            out_dir=args.out or settings.snapshot_dir,
            exporter_commit=current_commit(),
        )
        export_window(request, now)
    except ValidationError as exc:
        parser.error("; ".join(f"{error['loc'][0]}: {error['msg']}" for error in exc.errors()))
    except ValueError as exc:
        parser.error(str(exc))
    return request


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


async def run_export(request: ExportRequest, settings: Settings, now: datetime) -> SnapshotLayout:
    """Export through one HTTP client shared by every source."""
    async with httpx.AsyncClient(timeout=settings.telemetry_timeout_s) as client:
        return await export_snapshot(request, TelemetrySources.from_settings(settings, client), now)


def main(argv: list[str]) -> int:
    """Run the export from the command line; return the process exit code."""
    settings = get_settings()
    now = datetime.now(UTC)
    request = parse_request(argv, settings, now)
    configure_logging(settings, PROCESS_NAME)  # before any request, or httpx logs the URLs
    try:
        layout = asyncio.run(run_export(request, settings, now))
    except AppError as exc:
        print(f"export failed: {exc.detail}", file=sys.stderr)
        return 1
    print(summarise(layout))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

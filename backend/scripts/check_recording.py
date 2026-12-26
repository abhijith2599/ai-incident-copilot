"""Fail when a fresh recording is not clean enough to judge an agent on.

Usage: python scripts/check_recording.py --ground-truth FILE [--foreign TEXT ...] SNAPSHOT
It is for the scorer's side only, because it reads the answer. `--foreign` is a text that only another fault
leaves behind. Exit code 1 on findings.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, Final

import duckdb

from copilot.engine.telemetry.snapshot.format import (
    SOURCE_FILES,
    SOURCES,
    SnapshotLayout,
    SnapshotManifest,
    read_manifest,
    verify_hashes,
)

MAX_TRAFFIC_GAP: Final = timedelta(seconds=60)
# Whatever the fault is, a recording shows this many releases and as many starts without one.
EVENTS_PER_KIND: Final = 2
ON_BOTH_SIDES: Final = 2
CLEAN_COMMIT: Final = re.compile(r"[0-9a-f]{40}")
SERVER_START: Final = "Started server process%"
TEXT_COLUMNS: Final = {"logs": ("message", "attributes"), "spans": ("operation", "attributes")}

Record = dict[str, Any]  # parsed JSON is untyped by nature


def _query(snapshot: Path, source: str, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with duckdb.connect(":memory:") as connection:
        path = (snapshot / f"{source}.parquet").as_posix().replace("'", "''")
        connection.execute("SET TimeZone = 'UTC'")
        return connection.execute(sql.format(table=f"read_parquet('{path}')"), list(params)).fetchall()


def check_manifest(manifest: SnapshotManifest) -> list[str]:
    """Every source is complete and the exporting code can be looked up."""
    found = [f"{source} is unavailable" for source in SOURCES if manifest.sources[source] != "ok"]
    if not CLEAN_COMMIT.fullmatch(manifest.exporter_commit or ""):
        found.append(f"exported from {manifest.exporter_commit}, not from a clean commit")
    return found


def check_alert(manifest: SnapshotManifest, alerts: Sequence[Record], truth: Record) -> list[str]:
    """The snapshot is centred on an alert that the fault caused."""
    if not alerts:
        return ["no alert"]
    if manifest.started_at <= datetime.fromisoformat(truth["started_at"]):
        return ["the alert is older than the fault"]
    return []


def check_traffic(snapshot: Path, manifest: SnapshotManifest) -> list[str]:
    """Shoppers were there all the time."""
    sql = "SELECT ts FROM {table} WHERE service = 'gateway' AND message = 'request' ORDER BY ts"
    times = [manifest.window.start, *(ts for (ts,) in _query(snapshot, "logs", sql)), manifest.window.end]
    gap, start = max((later - earlier, earlier) for earlier, later in pairwise(times))
    if gap <= MAX_TRAFFIC_GAP:
        return []
    return [f"no gateway request for {gap.total_seconds():.0f} s after {start.isoformat()}"]


def check_events(
    snapshot: Path, manifest: SnapshotManifest, deploys: Sequence[Record], truth: Record
) -> list[str]:
    """The planned harmless events are all visible, on both sides of the fault, and nothing else happened."""
    decoys, fault_at = truth["decoys"], datetime.fromisoformat(truth["started_at"])
    times = [datetime.fromisoformat(decoy["at"]) for decoy in decoys]
    found = [
        f"{decoy['kind']} of {decoy['service']} is outside the window"
        for decoy, at in zip(decoys, times, strict=True)
        if not manifest.window.start <= at < manifest.window.end
    ]
    if len({at < fault_at for at in times}) != ON_BOTH_SIDES:
        found.append("the harmless events are not on both sides of the fault")
    shown = {deploy["commit_sha"] for deploy in deploys}
    found += [f"release {decoy['sha']} is missing" for decoy in decoys if decoy["sha"] not in {None, *shown}]
    ((starts,),) = _query(snapshot, "logs", "SELECT count(*) FROM {table} WHERE message LIKE ?", SERVER_START)
    if (len(deploys), starts - len(deploys)) != (EVENTS_PER_KIND, EVENTS_PER_KIND):
        found.append(f"{len(deploys)} releases and {starts} process starts, expected 2 and 4")
    return found


def check_foreign(snapshot: Path, foreign: Sequence[str]) -> list[str]:
    """Nothing is left of an earlier fault."""
    deploys = (snapshot / SOURCE_FILES["deploys"]).read_text(encoding="utf-8")
    # Diffs are JSON strings, so a quote in the text is escaped there.
    found = [f"deploys show {text!r}" for text in foreign if json.dumps(text)[1:-1] in deploys]
    for source, columns in TEXT_COLUMNS.items():
        condition = " OR ".join(f"contains({column}, ?)" for column in columns)
        for text in foreign:
            sql = f"SELECT count(*) FROM {{table}} WHERE {condition}"  # noqa: S608  # fixed column names
            ((hits,),) = _query(snapshot, source, sql, *[text] * len(columns))
            if hits:
                found.append(f"{hits} {source} show {text!r}")
    return found


def find_problems(snapshot: Path, truth: Record, foreign: Sequence[str]) -> list[str]:
    """Return every reason not to use the recording."""
    layout = SnapshotLayout(snapshot)
    manifest = read_manifest(layout)
    verify_hashes(layout, manifest)
    found = check_manifest(manifest)
    if found:
        return found
    alerts = json.loads((snapshot / SOURCE_FILES["alerts"]).read_text(encoding="utf-8"))
    deploys = json.loads((snapshot / SOURCE_FILES["deploys"]).read_text(encoding="utf-8"))
    return [
        *check_alert(manifest, alerts, truth),
        *check_traffic(snapshot, manifest),
        *check_events(snapshot, manifest, deploys, truth),
        *check_foreign(snapshot, foreign),
    ]


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    parser = argparse.ArgumentParser(description="Check one recording against its answer.")
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--ground-truth", type=Path, required=True)
    parser.add_argument("--foreign", action="append", default=[], metavar="TEXT")
    args = parser.parse_args(argv)
    truth = json.loads(args.ground_truth.read_text(encoding="utf-8"))
    problems = find_problems(args.snapshot, truth, args.foreign)
    for problem in problems:
        print(f"unusable recording: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

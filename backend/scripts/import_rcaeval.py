"""Download RCAEval RE3-OB smoke cases and import them as snapshots.

Run with `uv run --group external python scripts/import_rcaeval.py`. The dataset is public
(`phamquiluan/RCAEval`, MIT), so no token is sent. Case names encode the answer: they are written only to
the label files under `evals/ground_truth/external/`, never to a snapshot or to stdout.
"""

import argparse
import json
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import yaml

from copilot.core.config import BACKEND_ROOT, get_settings
from copilot.engine.telemetry.external.rcaeval import convert_case
from copilot.engine.telemetry.snapshot.provider import DEFAULT_MEMORY_LIMIT
from copilot.engine.telemetry.snapshot.writer import write_snapshot

DATASET: Final = "phamquiluan/RCAEval"
REVISION: Final = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
# Outside `backend/`: the case names are answers and `backend/config` is copied into the API image.
DEFAULT_CONFIG: Final = BACKEND_ROOT.parent / "evals" / "external" / "rcaeval_smoke.yaml"
LABELS_DIR: Final = BACKEND_ROOT.parent / "evals" / "ground_truth" / "external" / "rcaeval"
_CASE_NAME: Final = re.compile(r"^re3ob_(?P<service>[a-z]+)_(?P<fault>f\d+)_\d+$")


@dataclass(frozen=True, slots=True)
class ImportDirs:
    """Where snapshots and their scorer-only labels are written."""

    snapshots: Path
    labels: Path


def new_incident_id(now: datetime) -> str:
    """An opaque id built from the import time and random hex."""
    return f"inc-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def parse_case(case: str) -> re.Match[str]:
    """Split a case name into service and fault; reject anything that is not an RE3-OB case."""
    match = _CASE_NAME.match(case)
    if match is None:
        raise ValueError(f"{case!r} is not an RE3-OB case name")
    return match


def load_cases(config: Path) -> list[str]:
    """The validated case names listed in the config file."""
    cases = [str(case) for case in yaml.safe_load(config.read_text(encoding="utf-8"))["cases"]]
    for case in cases:
        parse_case(case)
    return cases


def download_case(case: str, cache_dir: Path) -> Path:
    """Download one case directory (never the whole suite) and return its path."""
    # Imported here: the package is in the `external` dependency group, which CI does not install.
    from huggingface_hub import snapshot_download

    parse_case(case)
    snapshot_download(
        repo_id=DATASET,
        repo_type="dataset",
        revision=REVISION,
        allow_patterns=[f"{case}/*"],
        local_dir=cache_dir,
        token=False,
    )
    return cache_dir / case


def import_case(case_dir: Path, dirs: ImportDirs, memory_limit: str = DEFAULT_MEMORY_LIMIT) -> str:
    """Convert a downloaded case, write its snapshot and labels, and return a name-free summary line."""
    match = parse_case(case_dir.name)
    incident_id = new_incident_id(datetime.now(UTC))
    header, tables = convert_case(case_dir, incident_id, memory_limit)
    label = _build_label(case_dir, match)  # before publishing: a bad case must leave nothing behind
    layout = write_snapshot(dirs.snapshots, header, tables)
    _write_label(dirs.labels / f"{incident_id}.json", label)
    counts = [
        f"{name}={table.num_rows}"
        for name, table in (("metrics", tables.metrics), ("logs", tables.logs), ("spans", tables.spans))
        if table is not None
    ]
    return f"{layout.root.name}: {' '.join(counts)}"


def _build_label(case_dir: Path, match: re.Match[str]) -> dict[str, str | int]:
    return {
        "case": case_dir.name,
        "root_cause_service": match["service"],
        "fault": match["fault"],
        "inject_time": int((case_dir / "inject_time.txt").read_text(encoding="utf-8").strip()),
    }


def _write_label(path: Path, label: dict[str, str | int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(label, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    """Import every configured case; print one line per snapshot."""
    parser = argparse.ArgumentParser(description="Import RCAEval RE3-OB smoke cases as snapshots.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    settings = get_settings()
    dirs = ImportDirs(settings.snapshot_dir, LABELS_DIR)
    for case in load_cases(args.config):
        case_dir = download_case(case, settings.rcaeval_cache_dir)
        print(import_case(case_dir, dirs, settings.duckdb_memory_limit))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

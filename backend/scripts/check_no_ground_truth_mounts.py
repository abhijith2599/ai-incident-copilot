"""Fail when a compose file mounts `ground_truth` into any service.

Usage: python scripts/check_no_ground_truth_mounts.py [COMPOSE_FILE ...]
With no arguments it checks infra/compose.yaml at the repo root, if that file exists. Exit code 1 on findings.
"""

import sys
from pathlib import Path
from typing import Any

import yaml

FORBIDDEN = "ground_truth"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMPOSE = REPO_ROOT / "infra" / "compose.yaml"


def volume_text(volume: Any) -> str:
    """Return the searchable text of a short-form (string) or long-form (mapping) volume entry."""
    if isinstance(volume, dict):
        return f"{volume.get('source', '')}:{volume.get('target', '')}"
    return str(volume)


def find_ground_truth_mounts(compose_path: Path) -> list[str]:
    """Return `service:volume` for every volume that mentions ground_truth."""
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}
    findings: list[str] = []
    for name, service in (document.get("services") or {}).items():
        for volume in (service or {}).get("volumes") or []:
            text = volume_text(volume)
            if FORBIDDEN in text:
                findings.append(f"{name}:{text}")
    return findings


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    paths = [Path(arg) for arg in argv] or ([DEFAULT_COMPOSE] if DEFAULT_COMPOSE.is_file() else [])
    findings = [f"{path}: {finding}" for path in paths for finding in find_ground_truth_mounts(path)]
    for finding in findings:
        print(f"ground-truth mount: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Fail when a compose file exposes eval answers or fault state to a container.

Usage: python scripts/check_no_ground_truth_mounts.py [COMPOSE_FILE ...]
With no arguments it checks every infra/compose*.y*ml at the repo root. Exit code 1 on findings.

A bind source is rejected when it is, contains or lies inside `evals/` or `backend/data/`, so a mounted
parent directory is caught too. Copilot services are also kept away from the fault injector's runtime state.
"""

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from copilot.core.paths import ANSWER_DIRS, FAULT_STATE_DIR, is_same_branch

FORBIDDEN = "ground_truth"
REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_GLOB = "compose*.y*ml"
COPILOT_SERVICES = frozenset({"api", "worker"})
COPILOT_PROFILE = "core"
COPILOT_DOCKERFILE = "api.Dockerfile"
_VARIABLE = re.compile(r"\$\{\w+(?::?-(?P<default>[^}]*))?[^}]*\}|\$\w+")
_DRIVE = re.compile(r"^[A-Za-z]:")

# Compose documents are untyped YAML, hence `Any` for their nodes.


def interpolate(text: str) -> str:
    """Apply `${VAR:-default}` defaults; variables without one stay, so the source cannot be verified."""
    return _VARIABLE.sub(lambda match: match["default"] or match[0], text)


def split_short_volume(volume: str) -> str | None:
    """Return the source of a `source:target[:mode]` entry, or None for an anonymous volume."""
    drive = _DRIVE.match(volume)
    start = drive.end() if drive else 0
    end = volume.find(":", start)
    return volume[:end] if end >= 0 else None


def is_bind_path(source: str) -> bool:
    """True for a host path, False for the name of a volume."""
    return source.startswith((".", "~", "$")) or "/" in source or "\\" in source or bool(_DRIVE.match(source))


def bind_source(volume: Any) -> str | None:
    """Return the host path a short- or long-form volume entry binds, if any."""
    if isinstance(volume, dict):
        source = volume.get("source")
        if volume.get("type", "bind") != "bind" or not source:
            return None
        return interpolate(str(source))
    short = split_short_volume(interpolate(str(volume)))
    return short if short and is_bind_path(short) else None


def resolve_source(source: str, compose_dir: Path) -> Path | None:
    """Resolve a bind source as compose does; None when it depends on an unknown variable or drive."""
    path = Path(source.replace("\\", "/")).expanduser()
    if "$" in source or (_DRIVE.match(source) and not path.is_absolute()):
        return None
    return (compose_dir / path).resolve()


def exposes_protected_path(
    source: str, compose_dir: Path, repo_root: Path, *, is_copilot: bool
) -> str | None:
    """Return why binding `source` is unsafe, or None when it is safe."""
    resolved = resolve_source(source, compose_dir)
    if resolved is None:
        return "cannot be verified"
    protected = [*ANSWER_DIRS, *([FAULT_STATE_DIR] if is_copilot else [])]
    for relative in protected:
        if is_same_branch(resolved, (repo_root / relative).resolve()):
            return f"exposes {relative}"
    return None


def is_copilot_service(name: str, service: dict[str, Any]) -> bool:
    """True for services that run copilot code or belong to the copilot's own stack."""
    build = service.get("build")
    dockerfile = str(build.get("dockerfile", "")) if isinstance(build, dict) else ""
    return (
        name in COPILOT_SERVICES
        or COPILOT_PROFILE in (service.get("profiles") or [])
        or dockerfile.endswith(COPILOT_DOCKERFILE)
    )


def shared_sources(document: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield `(owner, host path)` for bind-backed named volumes and file-based configs and secrets."""
    for name, volume in (document.get("volumes") or {}).items():
        device = ((volume or {}).get("driver_opts") or {}).get("device")
        if device:
            yield f"volume {name}", interpolate(str(device))
    for section in ("configs", "secrets"):
        for name, entry in (document.get(section) or {}).items():
            if (entry or {}).get("file"):
                yield f"{section} {name}", interpolate(str(entry["file"]))


def _service_findings(document: dict[str, Any], compose_dir: Path, repo_root: Path) -> Iterator[str]:
    for name, service in (document.get("services") or {}).items():
        service = service or {}
        is_copilot = is_copilot_service(name, service)
        for volume in service.get("volumes") or []:
            text = (
                f"{volume.get('source', '')}:{volume.get('target', '')}"
                if isinstance(volume, dict)
                else str(volume)
            )
            source = bind_source(volume)
            reason = source and exposes_protected_path(source, compose_dir, repo_root, is_copilot=is_copilot)
            if FORBIDDEN in text.casefold():
                yield f"{name}:{text}"
            elif reason:
                yield f"{name}:{text} ({reason})"


def find_ground_truth_mounts(compose_path: Path, repo_root: Path = REPO_ROOT) -> list[str]:
    """Return `service:volume` for every mount that exposes a protected path."""
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}
    compose_dir = compose_path.resolve().parent
    findings = list(_service_findings(document, compose_dir, repo_root))
    for owner, source in shared_sources(document):
        reason = exposes_protected_path(source, compose_dir, repo_root, is_copilot=True)
        if reason:
            findings.append(f"{owner}:{source} ({reason})")
    return findings


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    paths = [Path(arg) for arg in argv] or sorted((REPO_ROOT / "infra").glob(COMPOSE_GLOB))
    findings = [f"{path}: {finding}" for path in paths for finding in find_ground_truth_mounts(path)]
    for finding in findings:
        print(f"ground-truth mount: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Fail when a compose file exposes eval answers, fault state, signing keys or passwords to a container.

Usage: python scripts/check_no_ground_truth_mounts.py [COMPOSE_FILE ...]
With no arguments it checks every infra/compose*.y*ml at the repo root. Exit code 1 on findings.

A bind source is rejected when it is, contains or lies inside `evals/` or `backend/data/`, so a mounted
parent directory is caught too. The fault injector's runtime state and the shop's control folder are
closed to every service but the ones acted on. Of the signing keys only the folder of the public one may
be mounted, and the file of the private one by the worker, which signs with it. Of the database passwords
nothing may be: each service gets its own URL as a variable. The file `.env` with the provider keys goes
into no container, and only the worker may name a key, anywhere in its definition. The api, the tool
server and the migration must also get no `env_file` at all. Constructs that pull configuration from
elsewhere are findings, because they cannot be checked.
"""

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from copilot.core.compose_files import (
    COMPOSE_GLOB,
    NOT_VERIFIABLE,
    has_drive,
    indirections,
    interpolate,
    load_compose,
    resolve_source,
)
from copilot.core.paths import (
    ANSWER_DIRS,
    DATABASE_LOGIN_DIR,
    FAULT_STATE_DIR,
    MCP_KEY_DIR,
    MCP_PUBLIC_KEY_DIR,
    SHOP_CONTROL_DIR,
    is_same_branch,
    path_parts,
    protected_paths,
)

FORBIDDEN = "ground_truth"
KEY_FILE = ".env"
REPO_ROOT = Path(__file__).resolve().parents[2]
# Only the services the fault injector acts on may see its state; every other service is closed to it.
FAULT_STATE_SERVICES = frozenset({"gateway", "orders", "payments", "inventory", "toxiproxy"})

SIGNING_SERVICES = frozenset({"worker"})
SEALED_SERVICES = frozenset({"api", "mcp", "migrate"})
_KEY_NAME = re.compile(r"API_KEY|PRIVATE_KEY|SECRET_KEY", re.IGNORECASE)

# Compose documents are untyped YAML, hence `Any` for their nodes.


def split_short_volume(volume: str) -> str | None:
    """Return the source of a `source:target[:mode]` entry, or None for an anonymous volume."""
    start = 2 if has_drive(volume) else 0
    end = volume.find(":", start)
    return volume[:end] if end >= 0 else None


def is_bind_path(source: str) -> bool:
    """True for a host path, False for the name of a volume."""
    return source.startswith((".", "~", "$")) or "/" in source or "\\" in source or has_drive(source)


def bind_source(volume: Any) -> str | None:
    """Return the host path a short- or long-form volume entry binds, if any."""
    if isinstance(volume, dict):
        source = volume.get("source")
        if volume.get("type", "bind") != "bind" or not source:
            return None
        return interpolate(str(source))
    short = split_short_volume(interpolate(str(volume)))
    return short if short and is_bind_path(short) else None


def exposes_protected_path(
    source: str, compose_dir: Path, repo_root: Path, *, service: str = ""
) -> str | None:
    """Return why handing `source` to the container of `service` is unsafe, or None when it is safe."""
    resolved = resolve_source(source, compose_dir)
    if resolved is None:
        return "cannot be verified"
    protected = [*ANSWER_DIRS, DATABASE_LOGIN_DIR, KEY_FILE]
    if service not in FAULT_STATE_SERVICES:
        protected += [FAULT_STATE_DIR, SHOP_CONTROL_DIR]
    keys = [MCP_PUBLIC_KEY_DIR, *([f"{MCP_KEY_DIR}/private.pem"] if service in SIGNING_SERVICES else [])]
    if path_parts(resolved) not in [path_parts(path) for _, path in protected_paths(repo_root, *keys)]:
        protected.append(MCP_KEY_DIR)
    for relative, path in protected_paths(repo_root, *protected):
        if is_same_branch(resolved, path):
            return f"exposes {relative}"
    return None


def _env_files(service: dict[str, Any]) -> Iterator[str]:
    entries = service.get("env_file") or []
    for entry in entries if isinstance(entries, list) else [entries]:
        yield interpolate(str(entry.get("path", "") if isinstance(entry, dict) else entry))


def host_paths(service: dict[str, Any]) -> Iterator[tuple[str, str | None]]:
    """Yield `(description, host path)` for every way a service takes files from the host."""
    for volume in service.get("volumes") or []:
        is_long = isinstance(volume, dict)
        text = f"{volume.get('source', '')}:{volume.get('target', '')}" if is_long else str(volume)
        yield text, bind_source(volume)
    for path in _env_files(service):
        yield f"env_file {path}", path
    for rule in (service.get("develop") or {}).get("watch") or []:
        path = interpolate(str(rule.get("path", "")))
        yield f"watch {path}", path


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


def key_names(node: Any, place: str = "") -> Iterator[str]:
    """Yield every place in a service that names a key: a variable, its value, a command, a build argument."""
    if isinstance(node, dict):
        for name, value in node.items():
            where = f"{place} {name}".strip()
            if _KEY_NAME.search(str(name)):
                yield where
            else:
                yield from key_names(value, where)
    elif isinstance(node, list):
        for value in node:
            yield from key_names(value, place)
    elif _KEY_NAME.search(str(node)):
        yield place


def writable_keys(service: dict[str, Any]) -> Iterator[str]:
    """Yield the mounts through which a service could replace the private key."""
    for volume in service.get("volumes") or []:
        if not (bind_source(volume) or "").endswith("private.pem"):
            continue
        is_long = isinstance(volume, dict)
        if not (volume.get("read_only") is True if is_long else str(volume).endswith(":ro")):
            yield str(volume.get("source") if is_long else volume)


def _service_findings(document: dict[str, Any], compose_dir: Path, repo_root: Path) -> Iterator[str]:
    for name, service in (document.get("services") or {}).items():
        service = service or {}
        if "volumes_from" in service:
            yield f"{name}:volumes_from ({NOT_VERIFIABLE})"
        if name in SEALED_SERVICES and service.get("env_file"):
            yield f"{name}:env_file (may carry a key)"
        if name not in SIGNING_SERVICES:
            yield from (f"{name}:{place} (may carry a key)" for place in key_names(service))
        yield from (f"{name}:{mount} (must be read-only)" for mount in writable_keys(service))
        for text, source in host_paths(service):
            reason = source and exposes_protected_path(source, compose_dir, repo_root, service=name)
            if FORBIDDEN in text.casefold():
                yield f"{name}:{text}"
            elif reason:
                yield f"{name}:{text} ({reason})"


def find_ground_truth_mounts(compose_path: Path, repo_root: Path = REPO_ROOT) -> list[str]:
    """Return `service:volume` for every mount that exposes, or might expose, a protected path."""
    document = load_compose(compose_path)
    compose_dir = compose_path.resolve().parent
    findings = [*indirections(document), *_service_findings(document, compose_dir, repo_root)]
    for owner, source in shared_sources(document):
        reason = exposes_protected_path(source, compose_dir, repo_root)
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

"""Fail-closed reading of compose files, shared by the repository's leakage checks."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

COMPOSE_GLOB = "compose*.y*ml"
NOT_VERIFIABLE = "not verifiable, keep mounts in one file"
_VARIABLE = re.compile(r"\$\{\w+(?::?-(?P<default>[^}]*))?[^}]*\}|\$\w+")
_DRIVE = re.compile(r"^[A-Za-z]:")

# Compose documents are untyped YAML, hence `Any` for their nodes.


def load_compose(path: Path) -> dict[str, Any]:
    """Parse one compose file."""
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def interpolate(text: str) -> str:
    """Apply `${VAR:-default}` defaults; variables without one stay, so the value cannot be verified."""
    return _VARIABLE.sub(lambda match: match["default"] or match[0], text)


def has_drive(text: str) -> bool:
    """True when the text starts with a Windows drive letter."""
    return bool(_DRIVE.match(text))


def resolve_source(source: str, compose_dir: Path) -> Path | None:
    """Resolve a host path as compose does; None when it depends on an unknown variable or drive."""
    path = Path(source.replace("\\", "/")).expanduser()
    if "$" in source or (has_drive(source) and not path.is_absolute()):
        return None
    return (compose_dir / path).resolve()


def indirections(document: dict[str, Any]) -> Iterator[str]:
    """Yield every construct that pulls configuration from a place these checks do not read."""
    if "include" in document:
        yield f"include ({NOT_VERIFIABLE})"
    for name, service in (document.get("services") or {}).items():
        if "extends" in (service or {}):
            yield f"{name}:extends ({NOT_VERIFIABLE})"

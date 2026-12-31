"""Fail when a Docker image could contain eval answers, fault state, signing keys or passwords.

Usage: python scripts/check_image_contents.py [REPO_ROOT]
Every Dockerfile must not COPY or ADD from a protected directory, and every build context that holds one
must exclude it in its ignore file. Contexts come from infra/compose*.y*ml, else the repo root.
Exit code 1 on findings.
"""

import json
import os
import posixpath
import sys
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from copilot.core.compose_files import (
    COMPOSE_GLOB,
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
    SHOP_CONTROL_DIR,
    is_same_branch,
    path_parts,
    protected_paths,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED = (*ANSWER_DIRS, FAULT_STATE_DIR, SHOP_CONTROL_DIR, MCP_KEY_DIR, DATABASE_LOGIN_DIR)
SKIPPED_DIRS = frozenset({".git", ".venv", "node_modules"})
ANY_DEPTH = "**"
WILDCARDS = frozenset("*?[")
SECRETS_EXAMPLE = ".env.example"
# Additional contexts with these prefixes name an image or another service, not host files.
IMAGE_CONTEXTS = ("docker-image://", "service:")


def find_dockerfiles(repo_root: Path) -> list[Path]:
    """Return every Dockerfile in the repository."""
    found = []
    for path in sorted(repo_root.rglob("*ockerfile*")):
        name = path.name.lower()
        is_dockerfile = name.startswith("dockerfile") or name.endswith(".dockerfile")
        skipped = SKIPPED_DIRS.intersection(path.relative_to(repo_root).parts)
        if path.is_file() and is_dockerfile and not name.endswith(".dockerignore") and not skipped:
            found.append(path)
    return found


def _local_context(value: str, base: Path) -> Path | None:
    """Return the directory a build context names; None when it is remote or depends on a variable."""
    text = interpolate(value)
    return None if "://" in text or text.startswith("git@") else resolve_source(text, base)


def _additional_contexts(options: dict[str, Any]) -> Iterator[str]:
    entries = options.get("additional_contexts") or {}
    if isinstance(entries, dict):
        yield from (str(value) for value in entries.values())
    else:
        yield from (str(entry).partition("=")[2] for entry in entries)


def _additional_findings(options: dict[str, Any], base: Path, repo_root: Path) -> Iterator[str]:
    for value in _additional_contexts(options):
        if value.startswith(IMAGE_CONTEXTS):
            continue
        path = _local_context(value, base)
        if path is None:
            yield f"additional context {value} cannot be verified"
            continue
        exposed = [
            name for name, full in protected_paths(repo_root, *PROTECTED) if is_same_branch(path, full)
        ]
        if exposed:
            yield f"additional context {value} exposes {', '.join(exposed)}"


class Builds:
    """What the compose files build: the contexts of each Dockerfile, and findings about the entries."""

    def __init__(self, repo_root: Path) -> None:
        """Read every build entry of infra/compose*.y*ml."""
        self.repo_root = repo_root
        self.contexts: dict[Path, set[Path]] = {}
        self.findings: list[str] = []
        for compose in sorted((repo_root / "infra").glob(COMPOSE_GLOB)):
            self._read(compose)

    def _read(self, compose: Path) -> None:
        document = load_compose(compose)
        self.findings.extend(f"{compose.name}: {reason}" for reason in indirections(document))
        for name, service in (document.get("services") or {}).items():
            build = (service or {}).get("build")
            if build is None:
                continue
            options = build if isinstance(build, dict) else {"context": build}
            reasons = self._entry(options, compose.parent)
            self.findings.extend(f"{compose.name}: {name}: {reason}" for reason in reasons)

    def _entry(self, options: dict[str, Any], compose_dir: Path) -> Iterator[str]:
        yield from _additional_findings(options, compose_dir, self.repo_root)
        context = _local_context(str(options.get("context", ".")), compose_dir)
        if context is None:
            yield "build context cannot be verified"
            return
        for protected, path in protected_paths(self.repo_root, *PROTECTED):
            if _relative_parts(context, path) is not None:
                yield f"build context lies inside {protected}"
        if "dockerfile_inline" in options:
            yield "dockerfile_inline cannot be verified"
            return
        dockerfile = (context / interpolate(str(options.get("dockerfile", "Dockerfile")))).resolve()
        if dockerfile.is_file():
            self.contexts.setdefault(dockerfile, set()).add(context)
        else:
            yield f"dockerfile {dockerfile.name} not found, so it cannot be verified"


def copy_sources(dockerfile_text: str) -> Iterator[str]:
    """Yield the build-context sources of every COPY and ADD instruction."""
    joined = dockerfile_text.replace("\\\r\n", " ").replace("\\\n", " ")
    for line in joined.splitlines():
        instruction, _, rest = line.strip().partition(" ")
        if instruction.upper() not in {"COPY", "ADD"}:
            continue
        words = rest.split()
        flags = [word for word in words if word.startswith("--")]
        args = words[len(flags) :]
        if any(flag.startswith("--from=") for flag in flags) or not args or args[0].startswith("<<"):
            continue
        if args[0].startswith("["):
            args = json.loads(" ".join(args))
        yield from (source for source in args[:-1] if "://" not in source)


def _matches(pattern: tuple[str, ...], target: tuple[str, ...]) -> bool:
    """True when the pattern matches the target or one of its parent directories."""
    if pattern and pattern[0] == ANY_DEPTH:
        return any(_matches(pattern[1:], target[start:]) for start in range(len(target)))
    return 0 < len(pattern) <= len(target) and all(map(fnmatchcase, target, pattern))


def _pattern_parts(text: str) -> tuple[str, ...]:
    cleaned = posixpath.normpath(text.strip().removesuffix("/**")).lstrip("/")
    return () if cleaned == "." else tuple(cleaned.casefold().split("/"))


def is_excluded(ignore_text: str, target: tuple[str, ...]) -> bool:
    """True when the ignore patterns keep the target directory, and all of it, out of the context."""
    excluded = False
    for line in ignore_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.startswith("!"):
            excluded = excluded or _matches(_pattern_parts(line), target)
        elif _may_reinclude(_pattern_parts(line[1:]), target):
            excluded = False
    return excluded


def _may_reinclude(pattern: tuple[str, ...], target: tuple[str, ...]) -> bool:
    """True when a `!` pattern could let the target, or part of it, back in.

    Wildcards are not resolved: any wildcard counts, apart from the one for the secrets template.
    """
    if WILDCARDS.intersection("".join(pattern)):
        return pattern[-1] != SECRETS_EXAMPLE
    return _matches(pattern, target) or pattern[: len(target)] == target


def _relative_parts(path: Path, base: Path) -> tuple[str, ...] | None:
    parts, base_parts = path_parts(path), path_parts(base)
    return parts[len(base_parts) :] if parts[: len(base_parts)] == base_parts else None


def _copy_findings(dockerfile: Path, context: Path, repo_root: Path) -> Iterator[str]:
    base = _relative_parts(context, repo_root) or ()
    for source in copy_sources(dockerfile.read_text(encoding="utf-8")):
        if "$" in source:
            yield f"COPY {source} cannot be verified"
            continue
        parts = (*base, *_pattern_parts(source.replace("\\", "/")))
        for protected in PROTECTED:
            wanted = _pattern_parts(protected)
            if len(parts) >= len(wanted) and all(map(fnmatchcase, wanted, parts)):
                yield f"COPY {source} takes {protected}"


def _ignore_findings(dockerfile: Path, context: Path, repo_root: Path) -> Iterator[str]:
    specific = dockerfile.with_name(f"{dockerfile.name}.dockerignore")
    ignore = specific if specific.is_file() else context / ".dockerignore"
    text = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    for protected in PROTECTED:
        target = _relative_parts(repo_root / protected, context)
        if target and not is_excluded(text, target):
            yield f"build context includes {protected}; exclude it in {ignore.name}"


def find_image_leaks(repo_root: Path) -> list[str]:
    """Return every way a protected directory could reach an image."""
    repo_root = repo_root.resolve()
    builds = Builds(repo_root)
    findings = list(builds.findings)
    for dockerfile in sorted({*find_dockerfiles(repo_root), *builds.contexts}):
        name = Path(os.path.relpath(dockerfile, repo_root)).as_posix()
        for context in sorted(builds.contexts.get(dockerfile, {repo_root})):
            reasons = [
                *_copy_findings(dockerfile, context, repo_root),
                *_ignore_findings(dockerfile, context, repo_root),
            ]
            findings.extend(f"{name}: {reason}" for reason in reasons)
    return findings


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    findings = find_image_leaks(Path(argv[0]) if argv else REPO_ROOT)
    for finding in findings:
        print(f"image leak: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

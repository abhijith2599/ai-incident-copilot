"""Fail when a Docker image could contain eval answers or fault state.

Usage: python scripts/check_image_contents.py [REPO_ROOT]
Every Dockerfile must not COPY or ADD from a protected directory, and every build context that holds one
must exclude it in its ignore file. Contexts come from infra/compose*.y*ml, else the repo root.
Exit code 1 on findings.
"""

import json
import posixpath
import sys
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from copilot.core.paths import ANSWER_DIRS, FAULT_STATE_DIR, path_parts

REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED = (*ANSWER_DIRS, FAULT_STATE_DIR)
SKIPPED_DIRS = frozenset({".git", ".venv", "node_modules"})
ANY_DEPTH = "**"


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


def compose_contexts(repo_root: Path) -> dict[Path, set[Path]]:
    """Map each Dockerfile that compose builds to its build contexts."""
    contexts: dict[Path, set[Path]] = {}
    for compose in sorted((repo_root / "infra").glob("compose*.y*ml")):
        document = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
        for service in (document.get("services") or {}).values():
            build = (service or {}).get("build")
            if not build:
                continue
            options = build if isinstance(build, dict) else {"context": build}
            context = (compose.parent / options.get("context", ".")).resolve()
            dockerfile = (context / options.get("dockerfile", "Dockerfile")).resolve()
            contexts.setdefault(dockerfile, set()).add(context)
    return contexts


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
            continue
        pattern = _pattern_parts(line[1:])
        # A re-include of anything at or below the target lets part of it back in.
        inside = pattern[:1] != (ANY_DEPTH,) and all(map(fnmatchcase, target, pattern[: len(target)]))
        if inside or _matches(pattern, target):
            excluded = False
    return excluded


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
    """Return `dockerfile: reason` for every way a protected directory could reach an image."""
    repo_root = repo_root.resolve()
    contexts = compose_contexts(repo_root)
    findings: list[str] = []
    for dockerfile in find_dockerfiles(repo_root):
        name = dockerfile.relative_to(repo_root).as_posix()
        for context in sorted(contexts.get(dockerfile.resolve(), {repo_root})):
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

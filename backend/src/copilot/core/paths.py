"""Repository locations that must stay out of the copilot's reach, and path containment helpers.

Comparisons ignore case because Windows and macOS file systems do.
"""

from pathlib import PurePath
from typing import Final

# Scoring data, case names and injection times: whoever reads these can answer an eval without investigating.
ANSWER_DIRS: Final = ("evals", "backend/data")
# Live fault state written by the fault injector.
FAULT_STATE_DIR: Final = "data/shoplite-runtime"


def path_parts(path: PurePath) -> tuple[str, ...]:
    """Return the case-folded components of a path."""
    return tuple(part.casefold() for part in path.parts)


def is_same_branch(first: PurePath, second: PurePath) -> bool:
    """True when the paths are equal or one contains the other. Both must already be absolute."""
    return all(a == b for a, b in zip(path_parts(first), path_parts(second), strict=False))

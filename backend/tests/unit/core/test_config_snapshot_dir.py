from pathlib import Path

import pytest
from pydantic import ValidationError

from copilot.core.config import BACKEND_ROOT, Settings

REPO_ROOT = BACKEND_ROOT.parent


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "evals" / "ground_truth",
        REPO_ROOT / "evals" / "ground_truth" / "x",
        REPO_ROOT / "Evals" / "Ground_Truth",
        REPO_ROOT / "evals",
        REPO_ROOT,
        BACKEND_ROOT / ".." / "evals",
        REPO_ROOT / "evals" / "cases",
        BACKEND_ROOT / "data",
        BACKEND_ROOT / "data" / "rcaeval",
        REPO_ROOT / "data" / "shoplite-runtime",
        REPO_ROOT / "data" / "shoplite-control",
        REPO_ROOT / "data",
    ],
)
def test_snapshot_dir_touching_protected_paths_is_rejected(path: Path) -> None:
    with pytest.raises(ValidationError, match="SNAPSHOT_DIR"):
        Settings(snapshot_dir=path)


@pytest.mark.parametrize("path", [BACKEND_ROOT / "snapshots", REPO_ROOT / "data" / "snapshots"])
def test_snapshot_dir_beside_protected_paths_is_allowed(path: Path) -> None:
    assert Settings(snapshot_dir=path).snapshot_dir == path

"""Tests for the check that keeps eval answers out of Docker images."""

from pathlib import Path

import pytest

from scripts.check_image_contents import REPO_ROOT, find_image_leaks, main

IGNORE_ALL = "evals/\nbackend/data/\ndata/\n"


def make_repo(root: Path, dockerfile: str, ignore: str = IGNORE_ALL) -> Path:
    (root / "infra").mkdir()
    (root / "infra" / "api.Dockerfile").write_text(dockerfile, encoding="utf-8")
    (root / ".dockerignore").write_text(ignore, encoding="utf-8")
    return root


def test_repository_images_are_clean() -> None:
    assert find_image_leaks(REPO_ROOT) == []
    assert main([]) == 0


@pytest.mark.parametrize(
    "line",
    [
        "COPY evals ./evals",
        "COPY ./evals/ground_truth/ /gt/",
        "ADD --chown=a:a backend/data ./data",
        'COPY ["backend/data/rcaeval", "/x"]',
        "COPY backend/pyproject.toml \\\n  EVALS/x /y/",
        "COPY backend/dat* /y/",
        "COPY $SRC /y/",
    ],
)
def test_flags_copy_of_protected_paths(tmp_path: Path, line: str) -> None:
    assert len(find_image_leaks(make_repo(tmp_path, f"FROM x\n{line}\n"))) == 1


@pytest.mark.parametrize(
    "line",
    [
        "COPY backend/src ./src",
        "COPY backend/pyproject.toml backend/*.lock ./",
        "COPY --from=build /app/evals /x",
        "COPY . .",
        "ADD https://example.com/evals /x",
    ],
)
def test_allows_safe_copies(tmp_path: Path, line: str) -> None:
    assert find_image_leaks(make_repo(tmp_path, f"FROM x\n{line}\n")) == []


@pytest.mark.parametrize(
    "ignore",
    ["", "backend/data/\ndata/\n", IGNORE_ALL + "!evals/external\n", "evals/*.json\nbackend/data\ndata\n"],
)
def test_flags_context_without_exclusion(tmp_path: Path, ignore: str) -> None:
    findings = find_image_leaks(make_repo(tmp_path, "FROM x\n", ignore))
    assert "infra/api.Dockerfile: build context includes evals; exclude it in .dockerignore" in findings


def test_accepts_wildcard_exclusions_and_unrelated_reincludes(tmp_path: Path) -> None:
    ignore = "**/evals\n**/data/**\n!**/.env.example\n"
    assert find_image_leaks(make_repo(tmp_path, "FROM x\n", ignore)) == []


def test_narrow_compose_context_needs_no_exclusion(tmp_path: Path) -> None:
    make_repo(tmp_path, "FROM x\n", ignore="")
    (tmp_path / "infra" / "compose.yaml").write_text(
        "services:\n  web:\n    build: {context: ../demo, dockerfile: ../infra/api.Dockerfile}\n",
        encoding="utf-8",
    )
    assert find_image_leaks(tmp_path) == []


def test_dockerfile_specific_ignore_file_wins(tmp_path: Path) -> None:
    make_repo(tmp_path, "FROM x\n")
    (tmp_path / "infra" / "api.Dockerfile.dockerignore").write_text("data/\n", encoding="utf-8")
    assert main([str(tmp_path)]) == 1

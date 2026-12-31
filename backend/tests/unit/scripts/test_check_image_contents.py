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


def scan_compose(root: Path, body: str) -> list[str]:
    make_repo(root, "FROM x\n")
    (root / "infra" / "compose.yaml").write_text(body, encoding="utf-8")
    return find_image_leaks(root)


def build(options: str) -> str:
    return f"services:\n  web:\n    build: {options}\n"


@pytest.mark.parametrize(
    "body",
    ["include: [other.yaml]\n", "services:\n  web:\n    extends: {file: other.yaml, service: base}\n"],
)
def test_flags_include_and_extends(tmp_path: Path, body: str) -> None:
    (finding,) = scan_compose(tmp_path, body)
    assert "not verifiable" in finding


@pytest.mark.parametrize(
    "contexts", ["{gt: ../evals}", "[raw=../backend/data]", "{all: ..}", "{x: 'https://host/repo.git'}"]
)
def test_flags_additional_contexts(tmp_path: Path, contexts: str) -> None:
    options = f"{{context: .., dockerfile: infra/api.Dockerfile, additional_contexts: {contexts}}}"
    (finding,) = scan_compose(tmp_path, build(options))
    assert "additional context" in finding


def test_allows_image_and_config_additional_contexts(tmp_path: Path) -> None:
    contexts = "{base: 'docker-image://python', other: 'service:api', conf: ../infra}"
    options = f"{{context: .., dockerfile: infra/api.Dockerfile, additional_contexts: {contexts}}}"
    assert scan_compose(tmp_path, build(options)) == []


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ("../evals", "lies inside evals"),
        ("{context: ../backend/data/rcaeval}", "lies inside backend/data"),
        ("{context: .., dockerfile_inline: 'FROM x'}", "dockerfile_inline cannot be verified"),
        ("{context: '${SRC}'}", "build context cannot be verified"),
        ("{context: .., dockerfile: infra/missing}", "cannot be verified"),
    ],
)
def test_flags_unsafe_build_entries(tmp_path: Path, options: str, reason: str) -> None:
    assert any(reason in finding for finding in scan_compose(tmp_path, build(options)))


def test_checks_compose_dockerfiles_with_any_name(tmp_path: Path) -> None:
    (tmp_path / "web.build").write_text("FROM x\nCOPY evals /e\n", encoding="utf-8")
    findings = scan_compose(tmp_path, build("{context: .., dockerfile: web.build}"))
    assert findings == ["web.build: COPY evals takes evals"]


@pytest.mark.parametrize("line", ["!e*", "!*/external", "!**/*.yaml", "!eval?", "![e]vals"])
def test_wildcard_reinclude_counts_as_reincluding(tmp_path: Path, line: str) -> None:
    assert find_image_leaks(make_repo(tmp_path, "FROM x\n", f"{IGNORE_ALL}{line}\n"))


def test_flags_a_copy_of_the_control_folder(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "FROM x\nCOPY data/shoplite-control/demo.env ./\n")
    assert any("takes data/shoplite-control" in finding for finding in find_image_leaks(repo))

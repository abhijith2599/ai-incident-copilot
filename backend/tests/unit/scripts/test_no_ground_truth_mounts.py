"""Tests for the compose ground-truth mount check."""

from pathlib import Path

from scripts.check_no_ground_truth_mounts import find_ground_truth_mounts, main


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "compose.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_flags_short_form_volume(tmp_path: Path) -> None:
    path = write(tmp_path, "services:\n  worker:\n    volumes: ['../evals/ground_truth:/gt:ro']\n")
    assert find_ground_truth_mounts(path) == ["worker:../evals/ground_truth:/gt:ro"]


def test_flags_long_form_volume(tmp_path: Path) -> None:
    body = (
        "services:\n  api:\n    volumes:\n"
        "      - type: bind\n        source: ./evals/ground_truth\n        target: /gt\n"
    )
    assert find_ground_truth_mounts(write(tmp_path, body)) == ["api:./evals/ground_truth:/gt"]


def test_clean_compose_passes(tmp_path: Path) -> None:
    body = "services:\n  db:\n    volumes: ['pgdata:/var/lib/pg']\n  web: {}\nvolumes:\n  pgdata: {}\n"
    assert find_ground_truth_mounts(write(tmp_path, body)) == []


def test_empty_file_passes(tmp_path: Path) -> None:
    assert find_ground_truth_mounts(write(tmp_path, "")) == []


def test_main_exit_codes(tmp_path: Path) -> None:
    bad = write(tmp_path, "services:\n  w:\n    volumes: ['./ground_truth:/gt']\n")
    clean = tmp_path / "clean.yaml"
    clean.write_text("services:\n  w:\n    image: x\n", encoding="utf-8")
    assert main([str(bad)]) == 1
    assert main([str(clean)]) == 0

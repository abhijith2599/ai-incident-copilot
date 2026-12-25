"""Tests for the observability config checks. Docker itself is never called here."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.check_infra_configs import CHECKS, REPO_ROOT, build_command, load_images, main

COMPOSE = """\
services:
  prometheus: {image: "prom/prometheus:v0.0.1"}
  alertmanager: {image: "prom/alertmanager:v0.0.2"}
  loki: {image: "grafana/loki:0.0.3"}
  jaeger: {image: "jaegertracing/jaeger:0.0.4"}
  otel-collector: {image: "otel/collector:0.0.5"}
  api: {build: .}
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    prometheus = tmp_path / "infra" / "prometheus"
    for name in ("rules/gateway.rules.yml", "tests/gateway.rules.test.yml"):
        path = prometheus / name
        path.parent.mkdir(parents=True)
        path.touch()
    (tmp_path / "infra" / "compose.yaml").write_text(COMPOSE, encoding="utf-8")
    return tmp_path


class FakeDocker:
    """Records commands and answers with the given exit codes, then 0."""

    def __init__(self, *return_codes: int) -> None:
        self.commands: list[list[str]] = []
        self._codes = list(return_codes)

    def __call__(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        code = self._codes.pop(0) if self._codes else 0
        return subprocess.CompletedProcess(command, code, stdout="", stderr="bad field" if code else "")


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


def test_builds_docker_run_with_pinned_image_from_compose(repo: Path, docker: FakeDocker) -> None:
    assert main(repo) == 0
    first = docker.commands[0]
    assert first[first.index("--entrypoint") + 1 :] == [
        "/bin/promtool",
        "prom/prometheus:v0.0.1",
        "check",
        "config",
        "/etc/prometheus/prometheus.yml",
    ]


def test_stops_and_returns_1_on_first_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeDocker(0, 1)
    monkeypatch.setattr(subprocess, "run", fake)
    assert main(repo) == 1
    assert len(fake.commands) == 2
    assert "bad field" in capsys.readouterr().out


@pytest.mark.parametrize("folder", ["rules", "tests"])
def test_missing_rule_or_test_files_fail(
    folder: str, repo: Path, docker: FakeDocker, capsys: pytest.CaptureFixture[str]
) -> None:
    for path in (repo / "infra" / "prometheus" / folder).iterdir():
        path.unlink()
    assert main(repo) == 1
    assert f"no {folder}/*.yml" in capsys.readouterr().out


def test_rule_files_are_passed_as_container_paths(repo: Path, docker: FakeDocker) -> None:
    main(repo)
    assert docker.commands[1][-1] == "/etc/prometheus/rules/gateway.rules.yml"


def test_mount_paths_are_absolute_posix(repo: Path) -> None:
    command = build_command(CHECKS[0], load_images(repo / "infra" / "compose.yaml"), repo / "infra")
    assert command is not None
    volume = command[command.index("-v") + 1]
    assert volume == f"{(repo / 'infra' / 'prometheus').resolve().as_posix()}:/etc/prometheus:ro"
    assert "\\" not in volume


def test_collector_config_is_validated_as_the_compose_user(repo: Path, docker: FakeDocker) -> None:
    main(repo)
    command = next(command for command in docker.commands if "otel/collector:0.0.5" in command)
    assert command[-2:] == ["validate", "--config=/etc/otelcol-contrib/collector.yaml"]
    assert command[command.index("--user") + 1] == "0:0"


def test_missing_docker_returns_1(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_docker(*_: Any, **__: Any) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", no_docker)
    assert main(repo) == 1
    assert "could not run docker" in capsys.readouterr().out


def test_every_check_has_an_image_and_mount_in_the_real_compose_file() -> None:
    compose = REPO_ROOT / "infra" / "compose.yaml"
    images = load_images(compose)
    text = compose.read_text(encoding="utf-8")
    for check in CHECKS:
        assert check.service in images
        assert f"./{check.config_dir}:{check.mount}:ro" in text

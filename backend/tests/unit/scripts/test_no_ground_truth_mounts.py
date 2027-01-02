"""Tests for the compose ground-truth mount check."""

from pathlib import Path

import pytest

from scripts.check_no_ground_truth_mounts import REPO_ROOT, find_ground_truth_mounts, main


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


def scan(tmp_path: Path, volume: str, service: str = "api", extra: str = "") -> list[str]:
    """Check one volume entry in a compose file at <tmp>/infra, with <tmp> as the repo root."""
    infra = tmp_path / "infra"
    infra.mkdir(exist_ok=True)
    body = f"services:\n  {service}:\n    volumes:\n      - {volume}\n{extra}"
    return find_ground_truth_mounts(write(infra, body), tmp_path)


@pytest.mark.parametrize(
    "volume",
    [
        "'../evals:/evals'",
        "'..:/repo'",
        "'./..:/repo'",
        "'../..:/up'",
        "'../EVALS:/e'",
        "'..\\evals:/e'",
        "'../infra/../evals:/e'",
        "'../evals/external:/e'",
        "'../backend:/app'",
        "'../backend/data:/data'",
        "'../backend/data/rcaeval/case:/case'",
        "'../data/shoplite-runtime/demo.env:/demo.env'",
        "'../data/shoplite-control:/control'",
        "'../data:/data'",
        "'${HOST_DIR:-..}:/repo'",
        "'/:/host'",
        "{type: bind, source: ../backend, target: /app}",
        "{source: .., target: /repo}",
    ],
)
def test_flags_mounts_that_reach_protected_paths(tmp_path: Path, volume: str) -> None:
    assert len(scan(tmp_path, volume)) == 1


def test_flags_absolute_host_path(tmp_path: Path) -> None:
    assert len(scan(tmp_path, f"'{tmp_path.as_posix()}:/repo:ro'")) == 1


def test_flags_unresolvable_variable(tmp_path: Path) -> None:
    assert scan(tmp_path, "'${PWD}/infra:/x'") == ["api:${PWD}/infra:/x (cannot be verified)"]


@pytest.mark.parametrize(
    "volume",
    [
        "'./otel/config.yaml:/etc/otel/config.yaml:ro'",
        "'../demo/shoplite/load/locustfile.py:/mnt/locustfile.py:ro'",
        "'../backend/snapshots:/snapshots:ro'",
        "'pgdata:/var/lib/postgresql/data'",
        "'${VOLUME:-pgdata}:/data'",
        "'/var/lib/postgresql/data'",
        "'/var/run/docker.sock:/var/run/docker.sock:ro'",
        "{type: volume, source: pgdata, target: /data}",
        "{type: tmpfs, target: /tmp}",
    ],
)
def test_allows_legitimate_mounts(tmp_path: Path, volume: str) -> None:
    assert scan(tmp_path, volume) == []


@pytest.mark.parametrize("folder", ["shoplite-runtime", "shoplite-control"])
@pytest.mark.parametrize("service", ["gateway", "orders", "payments", "inventory", "toxiproxy"])
def test_fault_state_is_open_to_the_faulted_services(tmp_path: Path, service: str, folder: str) -> None:
    assert scan(tmp_path, f"'../data/{folder}:/runtime'", service=service) == []


@pytest.mark.parametrize("folder", ["shoplite-runtime", "shoplite-control"])
@pytest.mark.parametrize("service", ["api", "worker", "prometheus", "locust", "new-service"])
def test_fault_state_is_closed_to_every_other_service(tmp_path: Path, service: str, folder: str) -> None:
    assert len(scan(tmp_path, f"'../data/{folder}:/runtime'", service=service)) == 1


@pytest.mark.parametrize(
    "extra",
    [
        "volumes:\n  leak: {driver_opts: {type: none, o: bind, device: ../evals}}\n",
        "configs:\n  leak: {file: ../evals/x.yaml}\n",
        "secrets:\n  leak: {file: ../backend/data/x.txt}\n",
    ],
)
def test_flags_protected_paths_outside_service_volumes(tmp_path: Path, extra: str) -> None:
    assert len(scan(tmp_path, "'pgdata:/data'", extra=extra)) == 1


def test_repository_compose_files_pass() -> None:
    assert main([]) == 0
    assert find_ground_truth_mounts(REPO_ROOT / "infra" / "compose.yaml") == []


def scan_body(tmp_path: Path, body: str) -> list[str]:
    infra = tmp_path / "infra"
    infra.mkdir(exist_ok=True)
    return find_ground_truth_mounts(write(infra, body), tmp_path)


@pytest.mark.parametrize(
    "body",
    ["include: [other.yaml]\n", "services:\n  api:\n    extends: {file: other.yaml, service: base}\n"],
)
def test_flags_include_and_extends(tmp_path: Path, body: str) -> None:
    (finding,) = scan_body(tmp_path, body)
    assert "not verifiable" in finding


@pytest.mark.parametrize(
    "key",
    [
        "env_file: ../data/shoplite-runtime/demo.env",
        "env_file: [./web.env, ../data/shoplite-runtime/demo.env]",
        "env_file: [{path: ../data/shoplite-runtime/demo.env, required: false}]",
        "volumes_from: [toxiproxy]",
        "develop: {watch: [{path: ../evals, action: sync, target: /e}]}",
    ],
)
def test_flags_other_routes_into_a_container(tmp_path: Path, key: str) -> None:
    assert len(scan_body(tmp_path, f"services:\n  web:\n    {key}\n")) == 1


@pytest.mark.parametrize(
    "key",
    [
        "env_file: [{path: ./web.env, required: false}]",
        "volumes: ['./otel/collector.yaml:/etc/otel/config.yaml:ro']",
        "volumes: ['./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro']",
        "volumes: ['./prometheus/rules.yml:/etc/prometheus/rules.yml:ro']",
        "volumes: ['../demo/shoplite/load/locustfile.py:/mnt/locustfile.py:ro']",
        "volumes: ['/var/lib/docker/containers:/var/lib/docker/containers:ro']",
        "volumes: ['/var/run/docker.sock:/var/run/docker.sock:ro']",
    ],
)
def test_planned_stack_entries_stay_allowed(tmp_path: Path, key: str) -> None:
    assert scan_body(tmp_path, f"services:\n  otel-collector:\n    {key}\n") == []

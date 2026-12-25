"""Validate the observability configs with each tool's own checker, run from its pinned Docker image.

Usage: python scripts/check_infra_configs.py
Images come from infra/compose.yaml, so a version is written in one place. Stops at the first failure.
Exit code 1 when a config is invalid or Docker is not available.
"""

import subprocess
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK_TIMEOUT_S = 600  # the first run also pulls the image


@dataclass(frozen=True, slots=True)
class Check:
    """One validator command; `config_dir` under infra/ is mounted at `mount`, as in compose."""

    label: str
    service: str
    binary: str
    args: tuple[str, ...]
    config_dir: str
    mount: str
    files_glob: str | None = None  # matching files are appended to `args`; no match is a failure
    user: str | None = None  # default: the user of the image


CHECKS = (
    Check(
        "prometheus config",
        "prometheus",
        "/bin/promtool",
        ("check", "config", "/etc/prometheus/prometheus.yml"),
        "prometheus",
        "/etc/prometheus",
    ),
    Check(
        "prometheus rules",
        "prometheus",
        "/bin/promtool",
        ("check", "rules"),
        "prometheus",
        "/etc/prometheus",
        files_glob="rules/*.yml",
    ),
    Check(
        "prometheus rule tests",
        "prometheus",
        "/bin/promtool",
        ("test", "rules"),
        "prometheus",
        "/etc/prometheus",
        files_glob="tests/*.yml",
    ),
    Check(
        "alertmanager config",
        "alertmanager",
        "/bin/amtool",
        ("check-config", "/etc/alertmanager/alertmanager.yml"),
        "alertmanager",
        "/etc/alertmanager",
    ),
    Check(
        "loki config",
        "loki",
        "/usr/bin/loki",
        ("-verify-config", "-config.expand-env=true", "-config.file=/etc/loki/loki.yaml"),
        "loki",
        "/etc/loki",
    ),
    Check(
        "jaeger config",
        "jaeger",
        "/cmd/jaeger/jaeger-linux",
        ("validate", "--config=/etc/jaeger/jaeger.yaml"),
        "jaeger",
        "/etc/jaeger",
    ),
    Check(
        "otel collector config",
        "otel-collector",
        "/otelcol-contrib",
        ("validate", "--config=/etc/otelcol-contrib/collector.yaml"),
        "otel",
        "/etc/otelcol-contrib",
        user="0:0",  # as in compose; `validate` creates the state directory
    ),
)


def load_images(compose_path: Path) -> dict[str, str]:
    """Return the image of every compose service that names one."""
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    return {name: service["image"] for name, service in document["services"].items() if "image" in service}


def build_command(check: Check, images: Mapping[str, str], infra_dir: Path) -> list[str] | None:
    """Return the `docker run` command of a check, or None when the files it should check are missing."""
    host_dir = infra_dir / check.config_dir
    files: list[str] = []
    if check.files_glob:
        paths = sorted(host_dir.glob(check.files_glob))
        files = [f"{check.mount}/{path.relative_to(host_dir).as_posix()}" for path in paths]
        if not files:
            return None
    volume = f"{host_dir.resolve().as_posix()}:{check.mount}:ro"
    options = ["-v", volume, *(["--user", check.user] if check.user else []), "--entrypoint", check.binary]
    return ["docker", "run", "--rm", *options, images[check.service], *check.args, *files]


def failures(repo_root: Path) -> Iterator[str]:
    """Run the checks in order, printing one line for each that passes; yield a message for each failure."""
    infra_dir = repo_root / "infra"
    images = load_images(infra_dir / "compose.yaml")
    for check in CHECKS:
        command = build_command(check, images, infra_dir)
        if command is None:
            yield f"{check.label}: FAILED\nno {check.files_glob} in {infra_dir / check.config_dir}"
            continue
        result = subprocess.run(  # noqa: S603  # fixed commands from CHECKS, no shell
            command, capture_output=True, text=True, encoding="utf-8", timeout=CHECK_TIMEOUT_S, check=False
        )
        if result.returncode == 0:
            print(f"{check.label}: OK")
        else:
            yield f"{check.label}: FAILED\n{result.stdout}{result.stderr}"


def main(repo_root: Path = REPO_ROOT) -> int:
    """Run every check until one fails; return the process exit code."""
    try:
        failure = next(failures(repo_root), None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        failure = f"could not run docker: {exc}"
    if failure:
        print(failure)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

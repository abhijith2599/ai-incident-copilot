"""The collector must keep the fault proxy and every container that did not opt in out of the telemetry."""

import re
from typing import Any

import yaml

from scripts.check_infra_configs import REPO_ROOT
from tests.unit.scripts.test_alert_rules_leakage import COMPOSE_FILE, VISIBLE_SERVICES

# Parsed YAML is untyped, hence `Any`.
COLLECTOR: dict[str, Any] = yaml.safe_load(
    (REPO_ROOT / "infra" / "otel" / "collector.yaml").read_text(encoding="utf-8")
)
PIPELINES = COLLECTOR["service"]["pipelines"]


def test_container_metrics_are_limited_to_the_visible_services() -> None:
    assert COLLECTOR["receivers"]["docker_stats"]["excluded_images"] == ["*toxiproxy*"]
    condition = COLLECTOR["processors"]["filter/telemetry_visible"]["metric_conditions"][0]
    pattern = re.search(r'"(\^.*\$)"', condition)
    assert pattern
    services = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))["services"]
    assert {name for name in services if re.search(pattern[1], name)} == VISIBLE_SERVICES


def test_every_docker_stats_pipeline_applies_the_filter() -> None:
    docker = [p for p in PIPELINES.values() if "docker_stats" in p["receivers"]]
    assert docker
    assert all("filter/telemetry_visible" in p["processors"] for p in docker)


def test_logs_come_only_from_containers_that_opted_in() -> None:
    logs = [p for name, p in PIPELINES.items() if name.startswith("logs")]
    assert [p["receivers"] for p in logs] == [["file_log"]]
    drops = [op for op in COLLECTOR["receivers"]["file_log"]["operators"] if op["type"] == "filter"]
    assert [op["expr"] for op in drops] == [
        'attributes.attrs == nil or attributes.attrs["com.docker.compose.service"] == nil'
    ]


def test_toxiproxy_is_named_only_where_it_is_excluded() -> None:
    mentions = [
        line.strip() for line in yaml.safe_dump(COLLECTOR).splitlines() if "toxiproxy" in line.lower()
    ]
    assert mentions == ["- '*toxiproxy*'"]

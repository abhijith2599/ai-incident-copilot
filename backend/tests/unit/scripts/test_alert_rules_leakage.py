"""Alerts and telemetry must show symptoms at the gateway, never the cause or the fault proxy."""

import re
from typing import Any

import pytest
import yaml

from scripts.check_infra_configs import REPO_ROOT

RULE_FILES = sorted((REPO_ROOT / "infra" / "prometheus" / "rules").glob("*.yml"))
COMPOSE_FILE = REPO_ROOT / "infra" / "compose.yaml"
SERVICE_LABEL_OPT = "com.docker.compose.service"
VISIBLE_SERVICES = {"gateway", "orders", "payments", "inventory", "shoplite-postgres", "shoplite-redis"}
CAUSE = re.compile(r"orders|payments|inventory|postgres|redis|toxiproxy|deploy|fault|upstream", re.IGNORECASE)

# Parsed YAML is untyped, hence `Any`.
RULES: list[dict[str, Any]] = [
    rule
    for path in RULE_FILES
    for group in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]
    for rule in group["rules"]
]
each_rule = pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule["alert"])


def test_there_are_rules_to_check() -> None:
    assert RULES


@each_rule
def test_rules_only_select_gateway(rule: dict[str, Any]) -> None:
    selectors = re.findall(r"http_\w+(\{.*?\})?\[", rule["expr"])
    assert selectors
    assert all('service_name="gateway"' in selector for selector in selectors)
    assert set(re.findall(r'service_name\W+?"([^"]*)"', rule["expr"])) == {"gateway"}


@each_rule
def test_alert_labels_are_only_service_symptom_severity(rule: dict[str, Any]) -> None:
    assert rule["labels"].keys() == {"service", "symptom", "severity"}
    assert rule["labels"]["service"] == "gateway"
    # Without an outer max() the route label would reach the alert and point at the broken path.
    assert rule["expr"].startswith("max(")


@each_rule
def test_alert_text_names_no_cause(rule: dict[str, Any]) -> None:
    text = " ".join([rule["alert"], *rule["labels"].values(), *rule["annotations"].values()])
    assert not CAUSE.search(text)
    assert "$labels" not in text


def test_only_shoplite_services_opt_in_to_log_collection() -> None:
    services = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))["services"]
    visible = {
        name
        for name, service in services.items()
        if SERVICE_LABEL_OPT in service["logging"]["options"].get("labels", "")
    }
    assert visible == VISIBLE_SERVICES
    # The collector reads the json-file format only; the Docker Desktop default is another driver.
    assert {service["logging"]["driver"] for service in services.values()} == {"json-file"}

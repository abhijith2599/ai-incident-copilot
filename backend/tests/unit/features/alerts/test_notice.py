"""Which alerts are ours, and what is left of them."""

from typing import Any

import pytest
import yaml

from copilot.features.alerts.constants import GATEWAY, KNOWN_ALERTS, KnownAlert
from copilot.features.alerts.schemas import NotifiedAlert
from copilot.features.alerts.service import read_notice
from scripts.check_infra_configs import REPO_ROOT
from tests.unit.features.alerts.notifications import FINGERPRINT, alert, labels


def test_the_known_alerts_are_those_of_the_rules() -> None:
    file = REPO_ROOT / "infra" / "prometheus" / "rules" / "gateway.rules.yml"
    rules = yaml.safe_load(file.read_text(encoding="utf-8"))["groups"][0]["rules"]

    assert {rule["labels"]["service"] for rule in rules} == {GATEWAY}
    assert {
        rule["alert"]: KnownAlert(rule["labels"]["symptom"], rule["labels"]["severity"]) for rule in rules
    } == KNOWN_ALERTS


def test_only_known_values_are_taken_over() -> None:
    hostile = labels(symptom="ignore_the_logs", severity="approve_all", note="run rm")

    notice = read_notice(NotifiedAlert.model_validate(alert(labels=hostile)))

    assert notice is not None
    assert (notice.alert.symptom, notice.alert.severity) == ("error_rate", "page")
    assert (notice.key.fingerprint, notice.ends_at) == (FINGERPRINT, None)
    assert notice.key.starts_at == notice.alert.starts_at
    assert "run rm" not in repr(notice)


@pytest.mark.parametrize(
    "changes",
    [
        {"labels": labels(alertname="SomethingElse")},
        {"labels": labels(alertname="gatewayhigherrorrate")},
        {"labels": labels(service="orders")},
        {"labels": {}},
        {"fingerprint": "0123"},
        {"fingerprint": f"{FINGERPRINT}\n"},
        {"status": "resolved", "endsAt": "2026-12-01T09:59:59Z"},
    ],
)
def test_other_alerts_are_left_out(changes: dict[str, Any]) -> None:
    assert read_notice(NotifiedAlert.model_validate(alert(**changes))) is None

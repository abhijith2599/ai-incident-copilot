from datetime import timedelta

import pytest

from copilot.engine.telemetry.live.alerts import align_up, fingerprint
from tests.unit.engine.telemetry.analysis.builders import START, at


@pytest.mark.parametrize(
    ("name", "symptom", "expected"),
    [
        ("GatewayHighLatency", "latency", "2a7d4d06888d09cc"),
        ("GatewayHighErrorRate", "error_rate", "07149cd64d7c4f45"),
    ],
)
def test_fingerprint_is_the_one_alertmanager_gave(name: str, symptom: str, expected: str) -> None:
    """Both were recorded from the running stack."""
    labels = {"symptom": symptom, "alertname": name, "severity": "page", "service": "gateway"}
    assert fingerprint(labels) == expected


def test_align_up_keeps_a_full_step() -> None:
    assert align_up(START) == START
    assert align_up(START + timedelta(microseconds=1)) == align_up(at(15)) == at(15)

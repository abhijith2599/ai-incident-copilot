"""Which alert of an incident Prometheus confirms."""

from datetime import UTC, datetime, timedelta

import pytest

from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.telemetry.sources.prometheus import FiringAlert
from copilot.worker.confirm import choose, firing_now

NOW = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
ERRORS, LATENCY = "GatewayHighErrorRate", "GatewayHighLatency"


def ago(seconds: float) -> datetime:
    return NOW - timedelta(seconds=seconds)


def facts(name: str, began: float) -> AlertFacts:
    return AlertFacts(name=name, service="gateway", symptom="x", severity="page", starts_at=ago(began))


def fired(
    name: str = ERRORS,
    first: int = 90,
    last: int = 0,
    service: str = "gateway",
    gap: tuple[int, int] = (0, 0),
) -> FiringAlert:
    """Samples every 15 s, without those between the two numbers of `gap`."""
    times = [ago(second) for second in range(first, last - 1, -15) if not gap[1] < second < gap[0]]
    return FiringAlert({"alertname": name, "service": service}, times)


def chosen(known: list[AlertFacts], *alerts: FiringAlert, start: float = 600) -> AlertFacts | None:
    return choose(known, known[0], firing_now(alerts, known, ago(start), NOW), NOW)


def test_an_alert_that_fires_now_is_confirmed() -> None:
    alert = facts(ERRORS, 95)
    assert chosen([alert], fired()) == alert


@pytest.mark.parametrize(
    "other",
    [
        fired(last=30),  # over
        fired(LATENCY),
        fired(service="orders"),
        FiringAlert({"alertname": ERRORS, "service": "gateway"}, []),
    ],
)
def test_anything_else_is_not(other: FiringAlert) -> None:
    assert chosen([facts(ERRORS, 95)], other) is None


def test_the_job_s_own_alert_is_preferred_among_those_that_fit() -> None:
    own, other = facts(LATENCY, 90), facts(ERRORS, 95)
    assert chosen([own, other], fired(ERRORS), fired(LATENCY)) == own


def test_a_start_that_prometheus_never_saw_loses_against_a_real_one() -> None:
    forged, real = facts(ERRORS, 400), facts(ERRORS, 95)
    assert chosen([forged, real], fired()) == real
    assert chosen([forged], fired()) == forged


def test_only_the_last_unbroken_time_counts() -> None:
    old, new = facts(ERRORS, 500), facts(ERRORS, 95)
    assert chosen([old, new], fired(first=510, gap=(400, 100))) == new


def test_an_alert_from_before_the_time_that_was_looked_at_fits() -> None:
    old, forged = facts(ERRORS, 9000), facts(ERRORS, 300)
    assert chosen([old, forged], fired(first=600), start=600) == old


def test_an_alert_without_any_data_after_its_start_is_not_used() -> None:
    assert chosen([facts(ERRORS, 10)], fired(first=15)) is None

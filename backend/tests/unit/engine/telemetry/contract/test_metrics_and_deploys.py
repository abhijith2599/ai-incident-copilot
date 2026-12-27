import pytest

from copilot.engine.telemetry import MetricName, TelemetryProvider, UnavailableReason
from tests.unit.engine.telemetry.contract.conftest import Serve
from tests.unit.engine.telemetry.contract.scenario import (
    FIRST_SHA,
    FULL,
    SECOND_SHA,
    Scenario,
    at,
    deploy,
    incident,
    window,
)


async def test_samples_are_averaged_from_the_window_start(provider: TelemetryProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, window(15, 75), step_s=30)
    assert [(point.ts, point.value) for point in result.items] == [(at(15), 1.5), (at(45), 3.5)]
    assert result.truncated is False


async def test_series_without_samples_in_the_window_is_ok(provider: TelemetryProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, window(600, 900))
    assert (result.status, result.items) == ("ok", [])


async def test_missing_series_is_unavailable(provider: TelemetryProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.DB_CONNECTIONS, FULL)
    assert result.reason is UnavailableReason.NO_SUCH_SERIES


async def test_alerts_overlap_the_window(provider: TelemetryProvider) -> None:
    assert [a.name for a in (await provider.alerts(window(600, 900))).items] == ["GatewayHighErrorRate"]
    assert (await provider.alerts(window(0, 300))).items == []


async def test_alert_that_is_over_is_still_known(serve: Serve) -> None:
    [firing] = incident().alerts
    over = firing.model_copy(update={"starts_at": at(60), "ends_at": at(240), "status": "resolved"})
    provider = serve(Scenario(alerts=[over, firing]))
    times = [(a.status, a.starts_at, a.ends_at) for a in (await provider.alerts(FULL)).items]
    assert times == [("resolved", at(60), at(240)), ("firing", at(300), None)]
    [past] = (await provider.alerts(window(90, 200))).items
    assert (past.name, past.labels, past.ends_at) == (over.name, over.labels, at(240))
    assert (await provider.alerts(window(240, 300))).items == []


async def test_deploys_in_the_window_oldest_first(provider: TelemetryProvider) -> None:
    assert [d.deployed_at for d in (await provider.deploys(FULL)).items] == [at(10), at(120)]
    assert len((await provider.deploys(window(10, 120), "payments")).items) == 1
    assert (await provider.deploys(FULL, "orders")).items == []


async def test_diff_of_a_deployed_commit(provider: TelemetryProvider) -> None:
    for sha in (SECOND_SHA, SECOND_SHA[:7]):
        result = await provider.commit_diff("payments", sha)
        assert (result.status, result.truncated) == ("ok", False)
        assert "+b" in result.items[0].diff


@pytest.mark.parametrize("sha", [FIRST_SHA, "c" * 40, SECOND_SHA[:6], "HEAD", "--output=x", ""])
async def test_other_commits_are_not_found(provider: TelemetryProvider, sha: str) -> None:
    assert (await provider.commit_diff("payments", sha)).reason is UnavailableReason.NOT_FOUND


async def test_commit_of_another_service_looks_unknown(provider: TelemetryProvider) -> None:
    foreign = await provider.commit_diff("orders", SECOND_SHA)
    assert foreign == await provider.commit_diff("orders", "c" * 40)
    assert foreign == await provider.commit_diff("nope", SECOND_SHA)


async def test_ambiguous_prefix(serve: Serve) -> None:
    shas = ["abcdef1" + digit * 33 for digit in "23"]
    deploys = [deploy(sha, FIRST_SHA, n) for n, sha in enumerate(shas)]
    provider = serve(Scenario(deploys=deploys, diff=incident().diff))
    assert (await provider.commit_diff("payments", "abcdef1")).reason is UnavailableReason.AMBIGUOUS


async def test_samples_keep_the_time_they_were_taken(provider: TelemetryProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, window(10, 40), step_s=None)
    assert [(point.ts, point.value) for point in result.items] == [(at(15), 1), (at(30), 2)]

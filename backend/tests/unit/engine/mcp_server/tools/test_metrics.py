from datetime import timedelta
from typing import Any

import pytest

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry import MetricName, MetricPoint, QueryResult
from tests.unit.engine.mcp_server.tools.calling import ask
from tests.unit.engine.mcp_server.tools.stub_provider import StubProvider
from tests.unit.engine.telemetry.analysis.builders import at


def series(values: list[float], every_s: int = 15) -> QueryResult[Any]:
    return QueryResult.ok([MetricPoint(ts=at(every_s * n), value=value) for n, value in enumerate(values)])


async def test_extremes_come_from_single_samples_and_say_when() -> None:
    values = [0.0] * 120
    values[50] = values[51] = 0.9
    shown = (await ask(StubProvider(metric_range=series(values)), ToolName.ERROR_RATE))["series"]
    assert shown["max"] == {"value": 0.9, "at": "2026-12-01T10:12:30Z"}
    assert shown["min"] == {"value": 0.0, "at": "2026-12-01T10:00:00Z"}
    assert shown["last"] == {"value": 0.0, "at": "2026-12-01T10:29:45Z"}
    assert ["10:12:00", 0.45] in shown["points"]
    assert shown["step_s"] == 60


@pytest.mark.parametrize(("minutes", "step_s"), [(1, 15), (8, 30), (15, 30), (16, 60), (120, 240)])
async def test_there_are_at_most_thirty_points(minutes: int, step_s: int) -> None:
    provider = StubProvider(metric_range=series([1.0] * (minutes * 4)))
    end = (at(0) + timedelta(minutes=minutes)).isoformat()
    shown = (await ask(provider, ToolName.CPU_CORES, end=end))["series"]
    assert shown["step_s"] == step_s
    assert len(shown["points"]) <= 30


async def test_latency_is_shown_in_milliseconds() -> None:
    provider = StubProvider(metric_range=series([0.98754]))
    shown = (await ask(provider, ToolName.LATENCY_P95))["series"]
    assert (shown["unit"], shown["last"]["value"]) == ("ms", 987.5)
    assert provider.asked["metric_range"][1] is MetricName.LATENCY_P95


async def test_readings_carry_the_time_of_their_sample_not_of_a_bucket() -> None:
    samples = [MetricPoint(ts=at(second), value=second) for second in (7, 22, 37)]
    provider = StubProvider(metric_range=QueryResult.ok(samples))
    shown = (await ask(provider, ToolName.ERROR_RATE))["series"]
    assert provider.asked["metric_range"][3] is None
    assert shown["max"] == {"value": 37, "at": "2026-12-01T10:00:37Z"}
    assert shown["points"] == [["10:00:00", 22]]


async def test_no_sample_in_the_window_is_unavailable() -> None:
    answer = await ask(StubProvider(metric_range=series([])), ToolName.ERROR_RATE)
    assert answer == {
        "status": "unavailable",
        "untrusted": True,
        "truncated": False,
        "reason": "no_such_series",
    }


async def test_restarts_and_process_starts_are_known_independently() -> None:
    starts = QueryResult.ok([at(5)])
    only_starts = await ask(StubProvider(process_starts=starts), ToolName.CONTAINER_RESTARTS)
    assert only_starts["process_starts"] == ["2026-12-01T10:00:05Z"]
    assert only_starts["restarts_unavailable"] == "no_such_series"
    only_restarts = await ask(StubProvider(metric_range=series([0, 1])), ToolName.CONTAINER_RESTARTS)
    assert only_restarts["restarts"]["max"]["value"] == 1
    assert only_restarts["process_starts_unavailable"] == "no_such_series"
    assert "process_starts" not in only_restarts
    neither = await ask(StubProvider(), ToolName.CONTAINER_RESTARTS)
    assert neither["status"] == "unavailable"


async def test_a_crash_loop_shows_its_first_and_last_starts() -> None:
    provider = StubProvider(process_starts=QueryResult.ok([at(n) for n in range(60)]))
    answer = await ask(provider, ToolName.CONTAINER_RESTARTS)
    assert len(answer["process_starts"]) == 10
    assert answer["process_starts"][0].endswith("10:00:00Z")
    assert answer["process_starts"][-1].endswith("10:00:59Z")
    assert (answer["process_starts_total"], answer["truncated"]) == (60, True)

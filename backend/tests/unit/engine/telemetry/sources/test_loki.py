from datetime import timedelta

import httpx
import pytest
import respx

from copilot.engine.telemetry.models import LogLevel, LogRecord, TimeWindow
from copilot.engine.telemetry.sources import Fetched, LokiSource, TelemetrySourceError, loki
from tests.unit.engine.telemetry.sources.fake_loki import Entry, FakeLoki

BASE = "http://loki.test"
URL = f"{BASE}/loki/api/v1/query_range"
START_NS = 1_796_119_200 * 10**9  # 2026-12-01T10:00:00Z
END_NS = START_NS + 3600 * 10**9


@pytest.fixture
def source(client: httpx.AsyncClient) -> LokiSource:
    return LokiSource(client, BASE)


@pytest.fixture
def small_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loki, "PAGE_LIMIT", 5)


def serve(router: respx.MockRouter, entries: list[Entry]) -> FakeLoki:
    fake = FakeLoki(entries)
    router.get(URL).mock(side_effect=fake)
    return fake


def messages(fetched: Fetched[LogRecord]) -> list[str]:
    return [record.message for record in fetched.items]


async def test_loki_paginates_until_short_page(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    fake = serve(respx_mock, [Entry(START_NS + i, f"line {i}") for i in range(5012)])
    fetched = await source.query("gateway", window, 20_000)
    assert messages(fetched) == [f"line {i}" for i in range(5012)]
    assert not fetched.truncated
    assert len(fake.requests) == 2


async def test_loki_sends_ns_window_forward_and_selector(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    fake = serve(respx_mock, [])
    fetched = await source.query("shoplite-postgres", window, 20_000)
    assert fetched == Fetched([])
    assert dict(fake.requests[0]) == {
        "query": '{service_name="shoplite-postgres"}',
        "start": str(START_NS),
        "end": str(END_NS),
        "limit": "5000",
        "direction": "forward",
    }


@pytest.mark.usefixtures("small_pages")
@pytest.mark.parametrize("before", range(6))
async def test_loki_keeps_equal_timestamps_across_page_edges(
    before: int, source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    """Four lines share one nanosecond; shift them over every position relative to the page edge."""
    entries = [Entry(START_NS + i, f"before {i}") for i in range(before)]
    entries += [Entry(START_NS + 100, f"tied {i}") for i in range(4)]
    entries += [Entry(START_NS + 200 + i, f"after {i}") for i in range(7)]
    serve(respx_mock, entries)
    fetched = await source.query("gateway", window, 1000)
    assert messages(fetched) == [entry.line for entry in entries]
    assert not fetched.truncated


@pytest.mark.usefixtures("small_pages")
async def test_loki_keeps_identical_lines_that_share_a_timestamp(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    entries = [Entry(START_NS + i, "x") for i in range(3)] + [Entry(START_NS + 10, "same")] * 4
    serve(respx_mock, entries)
    assert messages(await source.query("gateway", window, 1000)) == ["x"] * 3 + ["same"] * 4


@pytest.mark.usefixtures("small_pages")
async def test_loki_keeps_same_line_from_different_streams(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    entries = [Entry(START_NS + 1, "same", (("container_id", str(i)),)) for i in range(4)]
    entries += [Entry(START_NS + 2 + i, "later") for i in range(3)]
    serve(respx_mock, entries)
    fetched = await source.query("gateway", window, 1000)
    ids = [record.attributes.get("container_id") for record in fetched.items]
    assert ids == ["0", "1", "2", "3", None, None, None]


@pytest.mark.usefixtures("small_pages")
async def test_loki_reports_truncation_when_one_instant_overflows_a_page(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    entries = [Entry(START_NS + 1, f"tied {i}") for i in range(9)] + [Entry(START_NS + 2, "after")]
    serve(respx_mock, entries)
    fetched = await source.query("gateway", window, 1000)
    assert messages(fetched) == [*(f"tied {i}" for i in range(5)), "after"]
    assert fetched.truncated


async def test_loki_terminates_when_a_full_page_ends_the_window(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loki, "PAGE_LIMIT", 2)
    fake = serve(respx_mock, [Entry(END_NS - 1, "a"), Entry(END_NS - 1, "b")])
    fetched = await source.query("gateway", window, 1000)
    assert messages(fetched) == ["a", "b"]
    assert len(fake.requests) == 2


@pytest.mark.usefixtures("small_pages")
@pytest.mark.parametrize(("available", "truncated"), [(11, False), (12, False), (13, True), (40, True)])
async def test_loki_stops_at_max_lines(
    available: int, truncated: bool, source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    serve(respx_mock, [Entry(START_NS + i // 3, f"line {i}") for i in range(available)])
    fetched = await source.query("gateway", window, 12)
    assert messages(fetched) == [f"line {i}" for i in range(min(available, 12))]
    assert fetched.truncated is truncated


@pytest.mark.usefixtures("small_pages")
@pytest.mark.parametrize("after", range(6))
async def test_loki_newest_keeps_equal_timestamps_across_page_edges(
    after: int, source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    entries = [Entry(START_NS + i, f"before {i}") for i in range(7)]
    entries += [Entry(START_NS + 100, "tied")] * 4
    entries += [Entry(START_NS + 200 + i, f"after {i}") for i in range(after)]
    fake = serve(respx_mock, entries)
    fetched = await source.query("gateway", window, 1000, newest=True)
    assert messages(fetched) == [entry.line for entry in entries]
    assert not fetched.truncated
    assert fake.requests[0]["direction"] == "backward"


@pytest.mark.usefixtures("small_pages")
@pytest.mark.parametrize(("available", "truncated"), [(12, False), (13, True), (40, True)])
async def test_loki_newest_keeps_the_last_lines_in_time_order(
    available: int, truncated: bool, source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    serve(respx_mock, [Entry(START_NS + i, f"line {i}") for i in range(available)])
    fetched = await source.query("gateway", window, 12, newest=True)
    assert messages(fetched) == [f"line {i}" for i in range(available - 12, available)]
    assert fetched.truncated is truncated


@pytest.mark.usefixtures("small_pages")
async def test_loki_newest_passes_an_instant_that_overflows_a_page(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    entries = [Entry(START_NS + 1, "before")] + [Entry(START_NS + 2, "tied")] * 9
    serve(respx_mock, entries)
    fetched = await source.query("gateway", window, 1000, newest=True)
    assert messages(fetched) == ["before", *["tied"] * 5]
    assert fetched.truncated


async def test_loki_ns_timestamps_to_utc(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    serve(respx_mock, [Entry(START_NS + 123_456_789, "hello")])
    record = (await source.query("gateway", window, 10)).items[0]
    assert record.ts == window.start + timedelta(microseconds=123_456)
    assert record.ts.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    ("labels", "level"),
    [
        ({"severity_text": "warning"}, LogLevel.WARN),
        ({"severity_text": "error", "detected_level": "info"}, LogLevel.ERROR),
        ({"detected_level": "fatal"}, LogLevel.ERROR),
        ({"detected_level": "unknown"}, LogLevel.INFO),
        ({}, LogLevel.INFO),
    ],
)
async def test_loki_level_comes_from_severity(
    labels: dict[str, str],
    level: LogLevel,
    source: LokiSource,
    window: TimeWindow,
    respx_mock: respx.MockRouter,
) -> None:
    serve(respx_mock, [Entry(START_NS, "hello", tuple(labels.items()))])
    assert (await source.query("gateway", window, 10)).items[0].level is level


async def test_loki_maps_trace_id_and_keeps_other_metadata(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    labels = (("trace_id", "ab" * 16), ("span_id", "cd" * 8), ("severity_text", "info"))
    serve(respx_mock, [Entry(START_NS, "hello", labels)])
    record = (await source.query("gateway", window, 10)).items[0]
    assert record.trace_id == "ab" * 16
    assert record.attributes == {"span_id": "cd" * 8}


async def test_loki_error_status_raises(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json={"status": "error"})
    with pytest.raises(TelemetrySourceError, match="loki: query failed"):
        await source.query("gateway", window, 10)


@pytest.mark.parametrize("service", ['gateway"} | line_format "x', "gateway\n", ""])
async def test_loki_rejects_service_that_could_change_the_query(
    service: str, source: LokiSource, window: TimeWindow
) -> None:
    with pytest.raises(ValueError, match="invalid service name"):
        await source.query(service, window, 10)


async def test_loki_rejects_zero_max_lines(source: LokiSource, window: TimeWindow) -> None:
    with pytest.raises(ValueError, match="max_lines"):
        await source.query("gateway", window, 0)

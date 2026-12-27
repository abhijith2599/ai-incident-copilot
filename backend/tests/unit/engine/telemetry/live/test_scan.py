import asyncio
from collections import Counter
from datetime import timedelta

import pytest

from copilot.engine.telemetry import Span, TimeWindow, TraceQuery, UnavailableReason
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.live import scan
from copilot.engine.telemetry.live.scan import TraceScan, held_part
from copilot.engine.telemetry.sources import Fetched, JaegerSource, TelemetrySourceError
from tests.unit.engine.telemetry.analysis.builders import START, at, span


class FakeJaeger(JaegerSource):
    """Holds one trace per second and returns at most `limit` of them, the newest first."""

    def __init__(self, seconds: int) -> None:
        self.spans_held = [
            span(f"{n}", trace_id=f"{n:032x}", start=at(n), operation="GET /x") for n in range(seconds)
        ]
        self.searches: list[TimeWindow] = []

    async def search(self, window: TimeWindow, limit: int, query: TraceQuery) -> Fetched[Span]:
        self.searches.append(window)
        hits = [s.trace_id for s in self.spans_held if window.start <= s.start <= window.end]
        kept = list(dict.fromkeys(hits[::-1]))[:limit]
        spans = [s for s in self.spans_held if s.trace_id in kept]
        return Fetched(spans, truncated=len(set(hits)) > limit)


async def scanned(jaeger: FakeJaeger, minutes: int) -> tuple[list[str], TraceScan]:
    window = TimeWindow(start=START, end=START + timedelta(minutes=minutes))
    pass_ = TraceScan(jaeger, window, TraceQuery())
    return [spans[0].trace_id async for spans in pass_.traces()], pass_


async def test_every_trace_is_seen_once() -> None:
    found, done = await scanned(FakeJaeger(630), minutes=11)
    assert (len(found), len(set(found)), done.truncated) == (630, 630, False)


async def test_trace_with_a_later_span_in_another_slice_is_seen_once() -> None:
    jaeger = FakeJaeger(0)
    jaeger.spans_held = [span("1", start=at(100)), span("2", "1", start=at(130))]
    found, _ = await scanned(jaeger, minutes=4)
    assert found == ["a" * 32]


async def test_cut_slice_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "MAX_TRACES_PER_SLICE", 25)
    found, done = await scanned(FakeJaeger(240), minutes=4)
    assert done.truncated
    assert 90 < len(set(found)) <= 100


async def test_budget_leaves_an_even_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "MAX_FETCHED_TRACES", 700)
    found, done = await scanned(FakeJaeger(1920), minutes=32)
    assert done.truncated
    assert 720 <= len(found) <= 732  # both ends of a search are included
    quarters = Counter(int(trace_id, 16) // 480 for trace_id in found)
    assert set(quarters) == {0, 1, 2, 3}
    assert max(quarters.values()) <= 2 * min(quarters.values())


class EndlessJaeger(FakeJaeger):
    """Answers every search with a full page of traces that all belong to another slice."""

    async def search(self, window: TimeWindow, limit: int, query: TraceQuery) -> Fetched[Span]:
        self.searches.append(window)
        early = START - timedelta(days=1)
        return Fetched([span("1", trace_id=f"{n:032x}", start=early) for n in range(limit)], truncated=True)


async def test_discarded_traces_use_up_the_budget() -> None:
    jaeger = EndlessJaeger(0)
    found, done = await scanned(jaeger, minutes=120)
    assert (found, done.truncated) == ([], True)
    assert len(jaeger.searches) == scan.MAX_FETCHED_TRACES // scan.MAX_TRACES_PER_SLICE


class SlowJaeger(FakeJaeger):
    """Answers the first `quick` searches at once and hangs on the others."""

    def __init__(self, seconds: int, quick: int) -> None:
        super().__init__(seconds)
        self.quick = quick

    async def search(self, window: TimeWindow, limit: int, query: TraceQuery) -> Fetched[Span]:
        if len(self.searches) >= self.quick:
            await asyncio.sleep(60)
        return await super().search(window, limit, query)


@pytest.mark.parametrize("quick", [0, 1, 3])
async def test_deadline_returns_what_was_read(quick: int) -> None:
    window = TimeWindow(start=START, end=START + timedelta(minutes=10))
    soon = asyncio.get_running_loop().time() + 0.2
    late = TraceScan(SlowJaeger(600, quick), window, TraceQuery(), deadline=soon)
    if quick:
        assert 60 * quick <= len([spans async for spans in late.traces()]) <= 61 * quick
        assert late.truncated
    else:
        with pytest.raises(NoAnswerError):
            _ = [spans async for spans in late.traces()]


class FlakyJaeger(FakeJaeger):
    """Fails every search for a slice that begins in the first `broken` minutes."""

    def __init__(self, seconds: int, broken: int) -> None:
        super().__init__(seconds)
        self.broken_until = START + timedelta(minutes=broken)

    async def search(self, window: TimeWindow, limit: int, query: TraceQuery) -> Fetched[Span]:
        if window.start < self.broken_until:
            raise TelemetrySourceError("jaeger: ReadTimeout")
        return await super().search(window, limit, query)


async def test_slice_that_fails_leaves_a_sample() -> None:
    found, done = await scanned(FlakyJaeger(600, broken=1), minutes=10)
    assert (len(found), done.truncated) == (540, True)


async def test_scan_without_any_slice_is_unavailable() -> None:
    with pytest.raises(NoAnswerError):
        await scanned(FlakyJaeger(600, broken=10), minutes=10)


async def test_forgotten_time_is_not_reported_as_quiet() -> None:
    jaeger = FakeJaeger(1200)
    jaeger.spans_held = jaeger.spans_held[600:]  # the first ten minutes were dropped
    window = TimeWindow(start=START, end=START + timedelta(minutes=20))
    held = await held_part(jaeger, window)
    assert held.end == window.end
    assert held.start == at(600)
    recent = TimeWindow(start=at(700), end=at(800))
    assert await held_part(jaeger, recent) == recent
    with pytest.raises(NoAnswerError) as caught:
        await held_part(jaeger, TimeWindow(start=START, end=at(500)))
    assert caught.value.reason is UnavailableReason.OUTSIDE_COVERAGE

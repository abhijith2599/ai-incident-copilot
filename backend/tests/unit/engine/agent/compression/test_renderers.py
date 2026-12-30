"""Single tools, where the example answers do not reach."""

import json

import pytest

from copilot.engine.agent.compression.text import number, quoted
from tests.unit.engine.agent.compression.samples import DAY, NOW, Json, diff, evidence, shown

AT = f"{DAY}T10:01:00Z"


def metric(values: list[float], start: str = "09:50:00", service: str = "web") -> str:
    hour, minute, _ = (int(part) for part in start.split(":"))
    points = [[f"{hour + (minute + i) // 60:02}:{(minute + i) % 60:02}:00", v] for i, v in enumerate(values)]
    window: Json = {"start": f"{DAY}T{start}Z", "end": f"{DAY}T10:03:00Z"}
    reading = {"value": max(values), "at": AT}
    series = {"unit": "ms", "min": reading, "max": reading, "last": reading, "step_s": 60, "points": points}
    return shown(
        evidence("latency_p95", {"window": window, "series": series}, service=service, **window)
    ).text


def trace(*steps: tuple[int, float, float]) -> str:
    spans = [
        {"depth": d, "service": "web", "op": f"s{i}", "at_ms": a, "ms": m}
        for i, (d, a, m) in enumerate(steps)
    ]
    answer = {"start": AT, "duration_ms": 100, "spans": spans}
    return shown(evidence("get_trace", answer, trace_id="3" * 32)).text


def test_a_metric_shows_its_usual_level_and_the_change() -> None:
    text = metric([50, 52, 48, 50, 50, 50, 51, 49, 300, 900, 910, 905])

    assert "baseline 50; max 910 at 10:01:00" in text
    assert "every 60 s from 09:55:00: 50 51 49 300 900 910 905" in text


def test_a_flat_metric_shows_all_values() -> None:
    assert "no clear change" in metric([50, 52, 48, 50, 50, 50, 51, 49])
    assert "from 09:50:00: 50 52 48 50 50 50 51 49" in metric([50, 52, 48, 50, 50, 50, 51, 49])


def test_without_earlier_values_there_is_no_baseline() -> None:
    assert "baseline" not in metric([50, 60], start="09:56:00")


def test_a_window_can_pass_midnight() -> None:
    window: Json = {"start": "2026-11-30T23:58:00Z", "end": f"{DAY}T00:02:00Z"}
    reading = {"value": 1, "at": "2026-11-30T23:59:00Z"}
    points = [["23:58:00", 1], ["00:01:00", 3]]
    series = {"unit": "ms", "max": reading, "last": reading, "step_s": 60, "points": points}
    text = shown(evidence("cpu_cores", {"window": window, "series": series}, service="web", **window)).text

    assert "2026-11-30T23:58:00-00:02:00" in text
    assert "baseline 2; no clear change" in text


def test_steps_that_overlap_are_not_counted_twice() -> None:
    text = trace((0, 0, 100), (1, 10, 50), (1, 20, 50), (1, 90, 50))

    assert '"s0" +0 100 own 30' in text


def test_short_steps_are_left_out_but_count_as_time_of_others() -> None:
    text = trace((0, 0, 100), (1, 10, 0.5), (1, 20, 40))

    assert '"s1"' not in text
    assert "1 steps under 1 ms not shown" in text
    assert "own 59.5" in text


def test_a_short_step_that_failed_is_shown() -> None:
    step = {"depth": 0, "service": "web", "op": "GET", "at_ms": 0, "ms": 0.2, "error": "refused"}
    answer = {"start": AT, "duration_ms": 1, "spans": [step]}

    assert '"GET" +0 0.2 FAILED "refused"' in shown(evidence("get_trace", answer, trace_id="3" * 32)).text


def test_a_diff_keeps_changed_lines_that_look_like_headers() -> None:
    change = (
        "diff --git a/q.sql b/q.sql\nindex 1..2 100644\n--- a/q.sql\n+++ b/q.sql\n"
        "@@ -1,3 +1,3 @@ here\n same\n--- old comment\n+++ new comment\n"
    )
    text = shown(diff(change)).text

    assert '"--- old comment"' in text
    assert '"+++ new comment"' in text
    assert "same" not in text
    assert "index 1..2" not in text
    assert text.count("q.sql") == 1


def test_a_diff_names_every_file_and_says_what_is_missing() -> None:
    change = (
        "diff --git a/a.py b/a.py\n@@ -1 +1 @@\n-x\ndiff --git a/old b/new\nrename from old\nrename to new\n"
    )
    text = shown(diff(change, omitted_hunks=2)).text

    assert ' of "a.py"' in text
    assert ' of "new"\n "rename from old"' in text
    assert "2 more hunks not listed" in text


def test_a_window_that_was_covered_only_in_part_is_named() -> None:
    covered: Json = {"start": f"{DAY}T10:00:00Z", "end": NOW["end"]}
    text = shown(evidence("recent_deploys", {"window": covered, "deploys": []}, **NOW)).text

    assert "recent_deploys 09:55:00-10:03:00 (covers only 10:00:00-10:03:00): no deploys" in text


def test_process_starts_beyond_the_listed_ones_are_counted() -> None:
    answer = {"window": NOW, "process_starts": [AT], "process_starts_total": 12}
    text = shown(evidence("container_restarts", answer, service="web", **NOW)).text

    assert "process starts 10:01:00 (the first and last of 12)" in text


def test_docker_restarts_are_counted_within_the_window() -> None:
    def text(low: int, high: int, **more: object) -> str:
        first, reached = ({"value": low, "at": f"{DAY}T09:55:00Z"}, {"value": high, "at": f"{DAY}T10:02:00Z"})
        series = {"unit": "restarts", "min": first, "max": reached if high > low else first, "last": reached}
        answer = {"window": NOW, "restarts": series, **more}
        return shown(evidence("container_restarts", answer, service="db", **NOW)).text

    assert "10:03:00: Docker restarts 4, last 10:02:00\n" in text(0, 4)
    assert "10:03:00: Docker restarts 1, last 10:02:00\n" in text(4, 5)
    assert "10:03:00: Docker restarts 0\n" in text(4, 4)
    assert "process starts 10:01:00; Docker restarts 1, last 10:02:00" in text(0, 1, process_starts=[AT])


def test_nothing_known_about_restarts_is_said() -> None:
    text = shown(evidence("container_restarts", {"window": NOW}, service="db", **NOW)).text

    assert "process starts not known" in text


def test_the_rest_of_a_call_is_not_called_the_callers_own_time() -> None:
    spans = [
        {"depth": 0, "service": "web", "op": "GET /", "at_ms": 0, "ms": 920},
        {"depth": 1, "service": "web", "op": "GET", "at_ms": 2, "ms": 916, "target": "orders:80"},
        {"depth": 2, "service": "orders", "op": "GET /orders", "at_ms": 20, "ms": 18},
    ]
    text = shown(
        evidence("get_trace", {"start": AT, "duration_ms": 920, "spans": spans}, trace_id="3" * 32)
    ).text

    assert '"GET /" +0 920 own 4\n' in text
    assert '"GET" > "orders:80" +2 916 not explained by callee 898\n' in text
    assert '"GET /orders" +20 18\n' in text


@pytest.mark.parametrize(("callee_ms", "is_shown"), [(40, True), (60, False), (None, True)])
def test_only_a_gap_that_explains_half_the_request_is_shown(callee_ms: int | None, is_shown: bool) -> None:
    gap = {"caller": "web", "target": "orders:80", "caller_ms": 90, "callee_ms": callee_ms}
    slow = {"trace_id": "3" * 32, "root": "web GET", "start": AT, "duration_ms": 100, "error": False}
    answer = {"window": NOW, "matched": 1, "traces": [slow | {"widest_gap": gap}]}
    result = shown(evidence("slow_traces", answer, service="web", **NOW))

    assert ("widest gap" in result.text) is is_shown
    assert bool(result.shown[0].connections) is is_shown


def test_a_tiny_rise_from_zero_is_no_clear_change() -> None:
    assert "no clear change" in metric([0, 0, 0, 0, 0, 0, 0, 15])
    assert "no clear change" not in metric([0, 0, 0, 0, 0, 0, 0, 25])


@pytest.mark.parametrize(
    ("value", "text"),
    [(0.00004, "0.00004"), (0.00123, "0.00123"), (0, "0"), (1e-9, "0"), (999.6, "1000"), (12345, "12345")],
)
def test_numbers_have_no_exponent(value: float, text: str) -> None:
    assert number(value) == text


@pytest.mark.parametrize("value", ["\U0001f600" * 300, '"' * 300, "x" * 5000, "\x00" * 90])
def test_the_length_is_limited_after_quoting(value: str) -> None:
    result = quoted(value)

    assert 380 < len(result) <= 400
    assert json.loads(result).removesuffix("\u2026") in value


def test_a_text_that_just_fits_is_not_cut() -> None:
    assert quoted("x" * 398) == f'"{"x" * 398}"'


def test_a_hunk_keeps_the_line_number_that_a_stack_frame_names() -> None:
    text = shown(diff("diff --git a/a.py b/a.py\n@@ -18,7 +19,9 @@ def pay():\n-x\n+y\n")).text

    assert ' "@@ +19 def pay():"\n "-x"\n "+y"' in text

from datetime import UTC, datetime, timedelta

import pytest

from copilot.engine.llm_gateway.quota import MINUTE, CountedCall, day_block_end, day_bounds, free_at
from copilot.engine.llm_gateway.registry import GOOGLE_RESET_TZ

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "start", "end", "hours"),
    [
        pytest.param("2026-12-30T07:59", "2026-12-29T08:00", "2026-12-30T08:00", 24, id="before-midnight"),
        pytest.param("2026-12-30T08:00", "2026-12-30T08:00", "2026-12-31T08:00", 24, id="at-midnight"),
        # Clocks go forward at 02:00 on 14 March 2027 and back at 02:00 on 7 November 2027.
        pytest.param("2027-03-14T09:30", "2027-03-14T08:00", "2027-03-15T07:00", 23, id="forward-before"),
        pytest.param("2027-03-14T20:00", "2027-03-14T08:00", "2027-03-15T07:00", 23, id="forward-after"),
        pytest.param("2027-11-07T08:30", "2027-11-07T07:00", "2027-11-08T08:00", 25, id="back-before"),
        pytest.param("2027-11-07T09:30", "2027-11-07T07:00", "2027-11-08T08:00", 25, id="back-second-1am"),
        pytest.param("2027-11-08T07:30", "2027-11-07T07:00", "2027-11-08T08:00", 25, id="back-last-hour"),
    ],
)
def test_the_pacific_day(now: str, start: str, end: str, hours: int) -> None:
    bounds = day_bounds(datetime.fromisoformat(f"{now}+00:00"), GOOGLE_RESET_TZ)

    assert bounds == (datetime.fromisoformat(f"{start}+00:00"), datetime.fromisoformat(f"{end}+00:00"))
    assert bounds[1] - bounds[0] == timedelta(hours=hours)


def rows(*ages_and_tokens: tuple[int, int]) -> list[CountedCall]:
    return [CountedCall(NOW - timedelta(seconds=age), tokens) for age, tokens in ages_and_tokens]


@pytest.mark.parametrize(
    ("calls", "limits", "free_in_s"),
    [
        ([], {"rpm": 1}, None),
        ([(50, 1)], {"rpm": 2}, None),
        ([(50, 1), (20, 1)], {"rpm": 2}, 10),
        ([(50, 1), (20, 1)], {"rpm": 1}, 40),
        ([(50, 10), (20, 80)], {"rpm": 9, "tpm": 100}, 10),
        ([(50, 10), (20, 95)], {"rpm": 9, "tpm": 100}, 40),
        ([(50, 10), (20, 70)], {"rpm": 9, "tpm": 100}, None),
    ],
)
def test_when_a_call_of_20_tokens_fits(
    calls: list[tuple[int, int]], limits: dict[str, int], free_in_s: int | None
) -> None:
    at = free_at(rows(*calls), limits["rpm"], limits.get("tpm"), 20, MINUTE)

    assert at == (None if free_in_s is None else NOW + timedelta(seconds=free_in_s))


@pytest.mark.parametrize(
    ("now", "end"),
    [
        ("2026-12-30T07:59", "2026-12-30T08:00"),
        ("2026-12-30T08:00", "2026-12-30T08:15"),
        ("2026-12-30T08:14", "2026-12-30T08:15"),
        ("2026-12-30T08:15", "2026-12-31T08:00"),
    ],
)
def test_a_day_block_right_after_the_reset_is_short(now: str, end: str) -> None:
    until = day_block_end(datetime.fromisoformat(f"{now}+00:00"), GOOGLE_RESET_TZ)

    assert until == datetime.fromisoformat(f"{end}+00:00")

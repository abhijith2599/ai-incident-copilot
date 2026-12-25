from datetime import UTC, datetime, timedelta, timezone

from copilot.engine.telemetry.sources.timestamps import (
    from_unix_ns,
    from_unix_seconds,
    to_rfc3339,
    to_unix_ns,
)

IST = timezone(timedelta(hours=5, minutes=30))
MOMENT = datetime(2026, 12, 1, 10, 0, 0, 123457, tzinfo=UTC)
MOMENT_NS = 1_796_119_200_123_457_000


def test_datetime_to_ns_is_exact_to_the_microsecond() -> None:
    assert to_unix_ns(MOMENT) == MOMENT_NS


def test_ns_to_datetime_drops_only_the_sub_microsecond_part() -> None:
    assert from_unix_ns(MOMENT_NS + 999) == MOMENT


def test_offset_datetimes_convert_as_the_same_instant() -> None:
    assert to_unix_ns(MOMENT.astimezone(IST)) == MOMENT_NS
    assert to_rfc3339(MOMENT.astimezone(IST)) == "2026-12-01T10:00:00.123457Z"


def test_float_seconds_round_to_the_millisecond() -> None:
    assert from_unix_seconds(1_796_119_200.123) == datetime(2026, 12, 1, 10, 0, 0, 123000, tzinfo=UTC)

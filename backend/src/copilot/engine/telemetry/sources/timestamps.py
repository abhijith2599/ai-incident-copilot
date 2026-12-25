"""Exact conversions between UTC datetimes and the backends' wire formats.

Nanosecond values go through integers only: a float cannot hold a current Unix time in nanoseconds.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Final

from pydantic import Field

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
NS_PER_US: Final = 1000
MS_PER_S: Final = 1000
_MAX_UNIX_S: Final = 253_402_300_799  # the last second of year 9999, where datetime ends
UnixNs = Annotated[int, Field(ge=0, lt=_MAX_UNIX_S * 10**9)]
UnixSeconds = Annotated[float, Field(ge=0, lt=_MAX_UNIX_S)]


def utc_now() -> datetime:
    """The current time."""
    return datetime.now(UTC)


def from_unix_ns(value: int) -> datetime:
    """UTC datetime of a nanosecond Unix time, rounded down to the microsecond."""
    return EPOCH + timedelta(microseconds=value // NS_PER_US)


def to_unix_ns(value: datetime) -> int:
    """Nanosecond Unix time of an aware datetime."""
    return (value - EPOCH) // timedelta(microseconds=1) * NS_PER_US


def from_unix_seconds(value: float) -> datetime:
    """UTC datetime of a Unix time in seconds with millisecond precision (Prometheus samples)."""
    return EPOCH + timedelta(milliseconds=round(value * MS_PER_S))


def to_rfc3339(value: datetime) -> str:
    """RFC 3339 text in UTC with a `Z` suffix."""
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

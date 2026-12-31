"""The one time format written for the shop."""

from datetime import UTC, datetime


def format_utc(moment: datetime) -> str:
    """Return the moment as UTC ISO-8601 with milliseconds and a `Z`."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

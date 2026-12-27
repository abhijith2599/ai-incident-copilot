"""Durations in the notation of Prometheus and Loki, such as `24h` or `1d12h`."""

import re
from datetime import timedelta
from typing import Final

_UNITS: Final = {"w": "weeks", "d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
_PART: Final = rf"(\d{{1,6}})([{''.join(_UNITS)}])"


def parse_retention(value: object) -> timedelta:
    """A positive duration; raise `ValueError` for anything else, also for `0`, which means "forever"."""
    if isinstance(value, str) and re.fullmatch(f"(?:{_PART})+", value):
        parts = re.findall(_PART, value)
        value = sum((timedelta(**{_UNITS[unit]: int(count)}) for count, unit in parts), timedelta())
    if not isinstance(value, timedelta) or value <= timedelta():
        raise ValueError("expected a positive duration such as 24h")
    return value

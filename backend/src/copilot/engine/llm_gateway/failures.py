"""Sorts the ways an attempt fails, by what can be done about them.

A failure keeps no text of the provider: an error body can repeat the request, or name the account.
"""

import re
from collections.abc import Mapping
from contextlib import suppress
from datetime import timedelta
from enum import StrEnum
from http import HTTPStatus
from math import isfinite
from typing import Any, Final, NamedTuple

_LONGEST_WAIT_S: Final = timedelta(days=1).total_seconds()
# Groq names the limit in its message: "... on tokens per day (TPD): Limit 200000, Used ...".
_GROQ_LIMIT: Final = re.compile(r"\b(?:requests|tokens) per (day|minute) \([RT]P[DM]\)")
_DURATION: Final = re.compile(r"(\d{1,9}(?:\.\d{1,9})?)s")  # how JSON writes a protobuf duration
# Groq refuses its own model's output with a 400 when it does not match the schema; another try can succeed.
_BAD_GENERATION: Final = "json_validate_failed"
_FLEX_CAPACITY: Final = 498  # Groq: no capacity at the moment
_TRY_AGAIN_STATUS: Final = frozenset({HTTPStatus.REQUEST_TIMEOUT, _FLEX_CAPACITY})


class FailureKind(StrEnum):
    """What went wrong. Safe to log and to store."""

    DAY_LIMIT = "day_limit"
    MINUTE_LIMIT = "minute_limit"
    UNKNOWN_LIMIT = "unknown_limit"  # a 429 that does not say which limit
    OVERLOADED = "overloaded"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    UNREADABLE = "unreadable"  # an answer without the fields that make it one
    TOO_LARGE = "too_large"
    REFUSED = "refused"  # trying again cannot help


class CallFailure(NamedTuple):
    """One failed attempt."""

    kind: FailureKind
    status: int | None = None
    wait_s: float | None = None  # as suggested by the provider


# Any: the body is JSON of a foreign service, so every level is checked before it is used.
def sort_failure(status: int, headers: Mapping[str, str], body: Any) -> CallFailure:
    """The failure behind an answer that is no success. `body` is the parsed JSON, or None."""
    error = _error_object(body)
    wait_s = _suggested_wait(headers, error)
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return CallFailure(_limit_kind(error), status, wait_s)
    if status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE:
        return CallFailure(FailureKind.TOO_LARGE, status)
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR or status in _TRY_AGAIN_STATUS:
        return CallFailure(FailureKind.OVERLOADED, status, wait_s)
    if error.get("code") == _BAD_GENERATION:
        return CallFailure(FailureKind.UNREADABLE, status)
    return CallFailure(FailureKind.REFUSED, status)


def _error_object(body: Any) -> dict[str, Any]:
    # Gemini's OpenAI-compatible endpoint wraps the object in a list of one.
    first = body[0] if isinstance(body, list) and body else body
    error = first.get("error") if isinstance(first, dict) else None
    return error if isinstance(error, dict) else {}


def _limit_kind(error: dict[str, Any]) -> FailureKind:
    named = " ".join(_gemini_quota_ids(error))
    match = _GROQ_LIMIT.search(str(error.get("message", "")))
    period = match.group(1) if match else ""
    # The day wins when both are named: waiting a minute would only burn another request.
    if "PerDay" in named or period == "day":
        return FailureKind.DAY_LIMIT
    if "PerMinute" in named or period == "minute":
        return FailureKind.MINUTE_LIMIT
    return FailureKind.UNKNOWN_LIMIT


def _details(error: dict[str, Any], type_name: str) -> list[dict[str, Any]]:
    details = error.get("details")
    if not isinstance(details, list):
        return []
    return [d for d in details if isinstance(d, dict) and str(d.get("@type", "")).endswith(type_name)]


def _gemini_quota_ids(error: dict[str, Any]) -> list[str]:
    lists = [detail.get("violations") for detail in _details(error, "google.rpc.QuotaFailure")]
    violations = [item for found in lists if isinstance(found, list) for item in found]
    return [str(item.get("quotaId", "")) for item in violations if isinstance(item, dict)]


def _suggested_wait(headers: Mapping[str, str], error: dict[str, Any]) -> float | None:
    delays = [str(detail.get("retryDelay", "")) for detail in _details(error, "google.rpc.RetryInfo")]
    matches = [_DURATION.fullmatch(delay) for delay in delays]
    seconds = [float(match.group(1)) for match in matches if match]
    with suppress(ValueError):  # absent, or a date, which no provider in use sends
        seconds.append(float(headers.get("retry-after", "")))
    usable = [value for value in seconds if isfinite(value) and value >= 0]
    return min(max(usable), _LONGEST_WAIT_S) if usable else None

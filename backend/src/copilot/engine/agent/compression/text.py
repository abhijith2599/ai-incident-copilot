"""How values are written. Whatever someone else wrote goes through `quoted` or `name`."""

import json
import re
from datetime import datetime
from typing import Final

from copilot.engine.agent.compression.personal_data import masked
from copilot.engine.agent.contracts import ToolRequest
from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN, TRUNCATION_MARK

_PLAIN_NAME_RE = re.compile(rf"{SERVICE_NAME_PATTERN}|^[0-9a-f]{{7,64}}$")
_CODE_WORD_RE = re.compile(r"[A-Za-z_]{1,40}")
# After quoting, because one emoji becomes twelve characters. Enough for a long line of code with its escapes.
_MAX_QUOTED_CHARS: Final = 400
_MAX_LABEL_CHARS: Final = 60
_DECIMALS: Final = 6
_FOUR_DIGITS: Final = 999.5  # rounds to 1000


def quoted(value: str) -> str:
    """Foreign text as a JSON string. Only ASCII, because other alphabets have line breaks and disguises."""
    return _quoted(value, _MAX_QUOTED_CHARS)


def label(value: str) -> str:
    """Foreign text shortened to what identifies it."""
    return _quoted(value, _MAX_LABEL_CHARS)


def name(value: str) -> str:
    """A service, commit or trace id: bare when it cannot be anything else, quoted otherwise."""
    return value if _PLAIN_NAME_RE.fullmatch(value) else quoted(value)


def code_word(value: str) -> str:
    """A level or a reason: one word of ours, quoted when it is not."""
    return value if _CODE_WORD_RE.fullmatch(value) else quoted(value)


def number(value: float) -> str:
    """Three digits, or all of them in front of the point: never "1e+03" or "4e-05"."""
    if abs(value) >= _FOUR_DIGITS:
        return f"{value:.0f}"
    short = f"{value:.3g}"
    return f"{value:.{_DECIMALS}f}".rstrip("0").rstrip(".") if "e" in short else short


def clock(moment: datetime, day: datetime) -> str:
    """The time in UTC, with its date when that is not the date of `day`."""
    return f"{moment:%H:%M:%S}" if moment.date() == day.date() else f"{moment:%Y-%m-%dT%H:%M:%S}"


def period(start: datetime, end: datetime, day: datetime) -> str:
    """A window."""
    return f"{clock(start, day)}-{clock(end, day)}"


def question(request: ToolRequest, day: datetime) -> str:
    """What was asked, in a few words."""
    words = [request.tool.value]
    for key, value in request.arguments.items():
        if key in ("start", "end") or value is False:
            continue
        if key in ("service", "commit", "trace_id"):
            words.append(name(value))
        else:
            words.append(f"{key}={quoted(value) if isinstance(value, str) else json.dumps(value)}")
    if "start" in request.arguments:
        start, end = (datetime.fromisoformat(request.arguments[key]) for key in ("start", "end"))
        words.append(period(start, end, day))
    return " ".join(words)


def _quoted(value: str, limit: int) -> str:
    value = masked(value)  # before the cut, which could leave half an address
    whole = json.dumps(value[:limit])
    if len(value) <= limit and len(whole) <= limit:
        return whole
    room, end = limit - len(json.dumps(TRUNCATION_MARK)), 0
    for char in value[:limit]:
        room -= len(json.dumps(char)) - len(json.dumps(""))
        if room < 0:
            break
        end += 1
    return json.dumps(value[:end] + TRUNCATION_MARK)

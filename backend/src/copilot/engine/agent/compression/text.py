"""How values are written. Whatever someone else wrote goes through `quoted` or `name`."""

import json
import re
from datetime import datetime
from typing import Final

from copilot.engine.agent.contracts import ToolRequest
from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN, TRUNCATION_MARK

_PLAIN_NAME_RE = re.compile(rf"{SERVICE_NAME_PATTERN}|^[0-9a-f]{{7,64}}$")
_CODE_WORD_RE = re.compile(r"[A-Za-z_]{1,40}")
_MAX_LABEL_CHARS: Final = 60
_FOUR_DIGITS: Final = 999.5  # rounds to 1000


def quoted(value: str) -> str:
    """Foreign text as a JSON string. Only ASCII, because other alphabets have line breaks and disguises."""
    return json.dumps(value)


def label(value: str) -> str:
    """Foreign text shortened to what identifies it. What counts is the length after quoting."""
    shown, result = value, quoted(value)
    while len(result) > _MAX_LABEL_CHARS:
        shown = shown[: min(len(shown) * 3 // 4, _MAX_LABEL_CHARS)]
        result = quoted(shown + TRUNCATION_MARK)
    return result


def name(value: str) -> str:
    """A service, commit or trace id: bare when it cannot be anything else, quoted otherwise."""
    return value if _PLAIN_NAME_RE.fullmatch(value) else quoted(value)


def code_word(value: str) -> str:
    """A level or a reason: one word of ours, quoted when it is not."""
    return value if _CODE_WORD_RE.fullmatch(value) else quoted(value)


def number(value: float) -> str:
    """Three digits, or all of them in front of the point: never "1e+03"."""
    return f"{value:.0f}" if abs(value) >= _FOUR_DIGITS else f"{value:.3g}"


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
            words.append(f"{key}={json.dumps(value)}")
    if "start" in request.arguments:
        start, end = (datetime.fromisoformat(request.arguments[key]) for key in ("start", "end"))
        words.append(period(start, end, day))
    return " ".join(words)

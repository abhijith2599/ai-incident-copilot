"""Says in one line where two requests differ. It goes to a terminal, so it shows little of them."""

import json
from itertools import zip_longest
from typing import Final

from copilot.core.constants import REDACTED, SECRET_VALUE_PATTERN
from copilot.engine.llm_gateway.contracts import ChatMessage, ChatRequest
from copilot.engine.recorder.messages import RecorderMessages

_BEFORE: Final = 30
_SHOWN: Final = 90


def first_difference(recorded: ChatRequest, asked: ChatRequest) -> str:
    """The first message and line that differ, else the names of the other fields that do."""
    for number, (old, new) in enumerate(zip_longest(recorded.messages, asked.messages), start=1):
        if old != new:
            return _of_message(number, old, new)
    before, after = recorded.model_dump(mode="json"), asked.model_dump(mode="json")
    # As text, like the hash: it tells 1 from 1.0 and one order of a schema's fields from another.
    names = [name for name in before if json.dumps(before[name]) != json.dumps(after[name])]
    return RecorderMessages.OTHER_FIELDS.format(names=", ".join(names))


def _of_message(number: int, old: ChatMessage | None, new: ChatMessage | None) -> str:
    if old is None:
        return RecorderMessages.NEW_MESSAGE.format(number=number, role=new.role if new else "")
    if new is None:
        return RecorderMessages.MISSING_MESSAGE.format(number=number, role=old.role)
    if old.role != new.role:
        return RecorderMessages.OTHER_ROLE.format(number=number, old=old.role, new=new.role)
    # Redacted before anything is cut: a part of a key no longer looks like one.
    before, after = (SECRET_VALUE_PATTERN.sub(REDACTED, text) for text in (old.content, new.content))
    if before == after:
        return RecorderMessages.HIDDEN_ONLY.format(number=number, role=old.role)
    lines = zip_longest(before.split("\n"), after.split("\n"))
    line, was, now = next((i, a, b) for i, (a, b) in enumerate(lines, start=1) if a != b)
    start = max(0, _common_length(was or "", now or "") - _BEFORE)
    return RecorderMessages.OTHER_LINE.format(
        number=number, role=old.role, line=line, was=_excerpt(was, start), now=_excerpt(now, start)
    )


def _common_length(first: str, second: str) -> int:
    pairs = zip(first, second, strict=False)
    return next((i for i, (a, b) in enumerate(pairs) if a != b), min(len(first), len(second)))


def _excerpt(line: str | None, start: int) -> str:
    if line is None:
        return RecorderMessages.NO_LINE
    # As JSON: printable ASCII, so nothing in it reaches the terminal and every space shows.
    return json.dumps(line[start : start + _SHOWN])

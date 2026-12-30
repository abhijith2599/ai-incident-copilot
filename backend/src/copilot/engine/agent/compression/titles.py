"""The first line of an answer. Only these lines begin with an evidence id."""

from datetime import datetime

from copilot.engine.agent.compression.answers import WindowView
from copilot.engine.agent.compression.blocks import Answer
from copilot.engine.agent.compression.text import period, question


def title(answer: Answer[WindowView], day: datetime) -> str:
    """The id, the question, and the time really covered when that is less."""
    return f"{answer.id} {question(answer.item.request, day)}{_real_window(answer, day)}"


def title_of_earlier(answer: Answer[WindowView], day: datetime) -> str:
    """The same for the answer that another one is compared with: only what differs from that one."""
    start, end = _asked(answer)
    return f"before: {answer.id} {period(start, end, day)}{_real_window(answer, day)}"


def _asked(answer: Answer[WindowView]) -> tuple[datetime, datetime]:
    start, end = (datetime.fromisoformat(answer.item.request.arguments[key]) for key in ("start", "end"))
    return start, end


def _real_window(answer: Answer[WindowView], day: datetime) -> str:
    window = answer.view.window
    if (window.start, window.end) == _asked(answer):
        return ""
    return f" (covers only {period(window.start, window.end, day)})"

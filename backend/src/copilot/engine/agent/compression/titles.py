"""The first line of an answer. Only these lines begin with an evidence id."""

from typing import Any

from copilot.engine.agent.compression.answers import WindowView
from copilot.engine.agent.compression.blocks import Answer, Rank, Unit
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import period, question


def title(answer: Answer[WindowView], scene: Scene) -> str:
    """The id, the question, and the time really covered when that is less."""
    return f"{answer.id} {question(answer.item.request, scene.start)}{_real_window(answer, scene)}"


def title_of_earlier(answer: Answer[WindowView], scene: Scene) -> str:
    """The same for the answer that another one is compared with. The usual window has a line of its own."""
    window = "" if has_usual_window(answer, scene) else f" {period(*answer.asked_window, scene.start)}"
    return f"before: {answer.id}{window}{_real_window(answer, scene)}"


def has_usual_window(answer: Answer[WindowView], scene: Scene) -> bool:
    """Whether it was asked about the same time as the other answers from before the alert."""
    return answer.asked_window == scene.before_window


def whole_answer(answer: Answer[Any], scene: Scene, rank: Rank) -> Unit:
    """The unit of an answer whose title says everything. Any: answers of all tools."""
    kind = f"the answer to {question(answer.item.request, scene.start)}"
    return Unit(text="", rank=rank, kind=kind, is_whole=True)


def _real_window(answer: Answer[WindowView], scene: Scene) -> str:
    window = answer.view.window
    if (window.start, window.end) == answer.asked_window:
        return ""
    return f" (covers only {period(window.start, window.end, scene.start)})"

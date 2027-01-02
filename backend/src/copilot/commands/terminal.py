"""Text for a terminal. Models and logs can write anything, so every printed line goes through here."""

import io
import re
import sys
import textwrap
import unicodedata
from typing import Final

from copilot.common.text import plain_text

WIDTH: Final = 110
# Letters, marks, numbers, punctuation, symbols and the plain space. Not: unassigned or private characters.
_VISIBLE: Final = frozenset("LMNPS")
# These count as letters or symbols and still look like nothing.
_BLANK: Final = frozenset("\u115f\u1160\u2800\u3164\uffa0\u034f\u17b4\u17b5")
_VARIATION: Final = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
# Links, images and HTML tags, for the day when somebody pastes a report into a chat or an issue.
_MARKUP: Final = re.compile(r"(?<=\])(?=[(\[])|(?<=<)(?=[A-Za-z/!?])")


def line(text: str, indent: int = 0, hang: int = 0) -> str:
    """`text` as one paragraph without anything a terminal obeys or a page renders.

    `indent` moves all of it, `hang` only the lines after the first, such as those below a bullet.
    """
    return textwrap.fill(
        harmless(text),
        WIDTH,
        initial_indent=" " * indent,
        subsequent_indent=" " * (indent + hang),
        break_on_hyphens=False,
        break_long_words=False,  # a path or a command must stay one piece
    )


def harmless(text: str) -> str:
    """`text` on one line, visible characters only, with markup broken by a space."""
    visible = "".join(char for char in _VARIATION.sub("", plain_text(text)) if _is_visible(char))
    return _MARKUP.sub(" ", visible)


def print_everything() -> None:
    """A Windows terminal often cannot encode every character; it shall show its code instead of failing."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


def _is_visible(char: str) -> bool:
    return char == " " or (unicodedata.category(char)[0] in _VISIBLE and char not in _BLANK)

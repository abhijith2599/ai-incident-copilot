"""Make text from logs, spans, commits and diffs safe to show to a language model.

The text stays what it is, data written by someone else; only what a reader can't see is taken out.
"""

import re
import unicodedata
from typing import Final

from copilot.core.logging import scrub_text
from copilot.engine.telemetry.limits import TRUNCATION_MARK

MAX_NAME_CHARS: Final = 100
MAX_TEXT_CHARS: Final = 300
# Terminal colour and cursor sequences, removed whole: without the escape character "[31m" would stay.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]{0,32}[ -/]?[@-~]")
# Control, format (bidi, zero-width, tags), surrogate, private, unassigned, and line or paragraph separator.
_HIDDEN_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Invisible although Unicode files them under letters, marks or symbols.
_BLANKS: Final = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")
_VARIATION_SELECTORS: Final = (range(0xFE00, 0xFE10), range(0xE0100, 0xE01F0), range(0x180B, 0x1810))
# How much of a long text is looked at per character shown: enough even when most of it is invisible.
_READ_PER_SHOWN: Final = 8
_KEPT_IN_CODE: Final = frozenset("\n\t")
# Some programs start a new line at these and some don't, which can hide code behind a comment.
_LINE_BREAKS: Final = "\r\x0b\x0c\x85\u2028\u2029"
_AS_SPACE: Final = str.maketrans(dict.fromkeys(f"\n\t{_LINE_BREAKS}", " "))
_AS_MARK: Final = str.maketrans(dict.fromkeys(_LINE_BREAKS, "\u23ce"))


def clean_line(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    """`text` on one line, without invisible characters or secrets, cut to `limit` characters."""
    read = text[: limit * _READ_PER_SHOWN]
    spaced = _ANSI_RE.sub("", read).translate(_AS_SPACE)
    line = " ".join(scrub_text(_visible(spaced)).split())
    is_whole = len(line) <= limit and len(read) == len(text)
    return line if is_whole else line[: limit - len(TRUNCATION_MARK)] + TRUNCATION_MARK


def clean_name(text: object) -> str:
    """A short value, such as an operation or an error type."""
    return clean_line(str(text), MAX_NAME_CHARS)


def clean_code(text: str) -> str:
    """Source text in full, with its lines and tabs. A disputed line break becomes a visible mark."""
    lines = _ANSI_RE.sub("", text).replace("\r\n", "\n").translate(_AS_MARK)
    return scrub_text(_visible(lines, keep=_KEPT_IN_CODE))


def _visible(text: str, keep: frozenset[str] = frozenset()) -> str:
    return "".join(char for char in text if char in keep or not _is_hidden(char))


def _is_hidden(char: str) -> bool:
    if char.isascii():
        return not char.isprintable()
    return (
        unicodedata.category(char) in _HIDDEN_CATEGORIES
        or char in _BLANKS
        or any(ord(char) in selectors for selectors in _VARIATION_SELECTORS)
    )

"""Remove what a reader can't see from logged text, then mask its secrets.

The order matters: an invisible character or a colour code inside a secret hides it from the mask, and so does
cutting it in half. So every use cleans first, masks second and cuts last.
"""

import re
import unicodedata
from typing import Final

from copilot.core.logging import scrub_text
from copilot.engine.telemetry.limits import TRUNCATION_MARK

# How much of a long text is looked at per character shown: enough even when most of it is invisible.
_READ_PER_SHOWN: Final = 8
_MAX_REMEMBERED: Final = 10_000  # characters; hostile text could otherwise fill the memory
# Terminal colour and cursor sequences, removed whole: without the escape character "[31m" would stay.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]{0,32}[ -/]?[@-~]")
# Control, format (bidi, zero-width, tags), surrogate, private, unassigned, and line or paragraph separator.
_HIDDEN_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Invisible although Unicode files them under letters, marks or symbols.
_BLANKS: Final = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")
_VARIATION_SELECTORS: Final = (range(0xFE00, 0xFE10), range(0xE0100, 0xE01F0), range(0x180B, 0x1810))
# Some programs start a new line at these and some don't, which can hide code behind a comment.
_LINE_BREAKS: Final = "\r\x0b\x0c\x85\u2028\u2029"
_AS_SPACE: Final = str.maketrans(dict.fromkeys(f"\n\t{_LINE_BREAKS}", " "))
_AS_MARK: Final = str.maketrans(dict.fromkeys(_LINE_BREAKS, "\u23ce"))


def readable_line(text: str) -> str:
    """`text` with line breaks as spaces and without invisible characters. Its secrets are still in it."""
    return _ANSI_RE.sub("", text).translate(_AS_SPACE).translate(_VISIBLE_IN_LINE)


def mask_line(text: str) -> str:
    """`text` as a reader may see it on one line: visible characters only and no secrets."""
    return scrub_text(readable_line(text))


def mask_code(text: str) -> str:
    """Source text with its lines and tabs. A disputed line break becomes a visible mark."""
    lines = _ANSI_RE.sub("", text).replace("\r\n", "\n").translate(_AS_MARK)
    return scrub_text(lines.translate(_VISIBLE_IN_CODE))


def short_line(text: str, limit: int) -> str:
    """`text` on one line, masked and cut to `limit` characters. Takes no longer for a huge text."""
    read = text[: limit * _READ_PER_SHOWN]
    is_cut = len(read) < len(text)
    line = " ".join(mask_line(read).split())
    if len(line) <= limit:
        if not is_cut:
            return line
        # The end of what was read would be shown, and it may be the first half of a secret.
        line = " ".join(mask_line(without_last_word(read)).split())
    return line[: limit - len(TRUNCATION_MARK)] + TRUNCATION_MARK


def without_last_word(text: str) -> str:
    """A text that was cut, without its last word: half a secret no longer looks like one."""
    return text[: len(text) - len(text.split()[-1])] if text and not text[-1].isspace() else text


def _is_hidden(char: str) -> bool:
    if char.isascii():
        return not char.isprintable()
    return (
        unicodedata.category(char) in _HIDDEN_CATEGORIES
        or char in _BLANKS
        or any(ord(char) in selectors for selectors in _VARIATION_SELECTORS)
    )


class _VisibleOnly(dict[int, int | None]):
    """A `str.translate` table that drops hidden characters and looks each character up only once."""

    def __init__(self, keep: str = "") -> None:
        super().__init__({ord(char): ord(char) for char in keep})

    def __missing__(self, code: int) -> int | None:
        shown = None if _is_hidden(chr(code)) else code
        if len(self) < _MAX_REMEMBERED:
            self[code] = shown
        return shown


_VISIBLE_IN_LINE: Final = _VisibleOnly()
_VISIBLE_IN_CODE: Final = _VisibleOnly(keep="\n\t")

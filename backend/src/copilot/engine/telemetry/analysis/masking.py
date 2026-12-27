"""Remove what a reader can't see from logged text, then mask its secrets.

The order matters: an invisible character or a colour code inside a secret hides it from the mask, and so does
cutting it in half. So every use cleans first, masks second and cuts last. It masks only once: masking the raw
text as well could catch half a secret and leave the other half looking harmless.
"""

import re
import unicodedata
from typing import Final

from copilot.core.constants import SECRET_VALUE_PATTERN
from copilot.core.logging import scrub_text
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS, TRUNCATION_MARK

# How much of a long text is looked at per character shown: enough even when most of it is invisible.
_READ_PER_SHOWN: Final = 8
# When a text is one huge word, this much beyond the limit must be known before its start is shown.
_LONGEST_SECRET: Final = 400
_MAX_REMEMBERED: Final = 10_000  # characters; hostile text could otherwise fill the memory
# Terminal sequences are removed whole, because what is left of one can hide the start of a secret: first
# strings such as window titles, then colours and cursor moves, then short ones. \x90-\x9f are 8-bit forms.
# None spans lines or takes the first letter of a secret for its own last one.
_NO_SECRET: Final = f"(?!{SECRET_VALUE_PATTERN.pattern})"
_TERMINAL_RE = re.compile(
    r"(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f])[^\x07\n\r\x0b\x0c\x1b\x80-\x9f\u2028\u2029]{0,500}(?:\x07|\x1b\\|\x9c)"
    rf"|(?:\x1b\[|\x9b)[0-?]{{0,64}}[ -/]{{0,8}}{_NO_SECRET}[@-~]"
    rf"|\x1b(?:[ -/]{{1,8}}{_NO_SECRET}[0-~]|[c78=>DEHMNOZ])"
)
_TERMINAL_MARK: Final = "\u241b"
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
    return _TERMINAL_RE.sub("", text).translate(_AS_SPACE).translate(_VISIBLE_IN_LINE)


def mask_line(text: str) -> str:
    """`text` as a reader may see it on one line: visible characters only and no secrets."""
    return _mask(text, is_cut=is_capped(text))


def mask_code(text: str) -> str:
    """Source text with its lines and tabs. A disputed line break becomes a visible mark.

    Nothing may be hidden from whoever reads a change, so terminal sequences move to the end of their line.
    """
    whole = text.removesuffix(TRUNCATION_MARK)
    is_cut = whole != text
    *lines, last = whole.replace("\r\n", "\n").split("\n")
    shown = [*(_code_line(line) for line in lines), _code_line(last, is_cut=is_cut)]
    return scrub_text("\n".join(shown)) + (TRUNCATION_MARK if is_cut else "")


def short_line(text: str, limit: int) -> str:
    """`text` on one line, masked and cut to `limit` characters. Takes no longer for a huge text."""
    read = text[: max(limit * _READ_PER_SHOWN, limit + _LONGEST_SECRET)]
    is_cut = len(read) < len(text) or is_capped(text)
    line = " ".join(_mask(read, is_cut=is_cut, enough=limit).split())
    if len(line) <= limit and not is_cut:
        return line
    return line.removesuffix(TRUNCATION_MARK)[: limit - len(TRUNCATION_MARK)] + TRUNCATION_MARK


def is_capped(text: str) -> bool:
    """Whether a provider cut this text at the cap for messages."""
    return len(text) >= MAX_MESSAGE_CHARS and text.endswith(TRUNCATION_MARK)


def _mask(text: str, *, is_cut: bool, enough: int = MAX_MESSAGE_CHARS) -> str:
    line = readable_line(text)
    if is_cut:
        # Half a secret no longer looks like one. A single huge word is kept when only its start is shown.
        whole = _without_last_word(line)
        is_huge = len(line.strip()) >= enough + _LONGEST_SECRET
        line = line if is_huge and not whole.strip() else whole
    return scrub_text(line)


def _code_line(line: str, *, is_cut: bool = False) -> str:
    shown = _TERMINAL_RE.sub("", line).translate(_AS_MARK).translate(_VISIBLE_IN_CODE)
    if is_cut:
        shown = _without_last_word(shown)
    sequences = "".join(_TERMINAL_RE.findall(line)).translate(_VISIBLE_IN_CODE)
    return f"{shown} {_TERMINAL_MARK}{sequences}" if sequences else shown


def _without_last_word(text: str) -> str:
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

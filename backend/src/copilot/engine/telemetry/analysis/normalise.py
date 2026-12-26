"""Mask the parts of a log message that change from line to line.

Messages can be hostile, so no pattern has nested or overlapping repeats: the work grows linearly.
"""

import re
from typing import Final

_URL: Final = "<url>"
_VALUE: Final = "<value>"
_TIME: Final = "<time>"
_ID: Final = "<id>"
_NUMBER: Final = "<n>"
_MAX_UNIT_CHARS: Final = 3

_STEPS: Final = (
    (re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,15}://[^\s\"'<>]+"), _URL),
    (re.compile(r"\"[^\"]*\"|(?<!\w)'[^']*'(?!\w)|`[^`]*`"), _VALUE),
    (
        re.compile(
            r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:[.,]\d{1,9})?(?:Z|[+-]\d\d:?\d\d)?(?!\d)",
        ),
        _TIME,
    ),
    (re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"), _ID),
    (re.compile(r"(?<![\w.])\d{1,20}(?:\.\d{1,20})?[eE][+-]?\d{1,3}\b"), _NUMBER),
)
_WORD_RE = re.compile(r"[^\W_]+")
# Decimals, clock times, IPv4 addresses and host ports.
_NUMBER_RUN_RE = re.compile(r"<n>(?:[.,:]<n>)+")


def normalise(message: str) -> str:
    """`message` with ids, numbers, times, URLs and quoted values masked, on one line."""
    for pattern, mask in _STEPS:
        message = pattern.sub(mask, message)
    message = _WORD_RE.sub(_mask_word, message)
    return " ".join(_NUMBER_RUN_RE.sub(_NUMBER, message).split())


def _mask_word(match: re.Match[str]) -> str:
    word = match[0]
    if word.isdecimal():
        return _NUMBER
    stem = word.rstrip("0123456789")
    if stem != word and not _has_digit(stem):
        return stem + _NUMBER  # worker12, SKU016
    if not _has_digit(word):
        return word
    unit = word.lstrip("0123456789")
    if len(unit) <= _MAX_UNIT_CHARS and unit.isalpha():
        return _NUMBER + unit  # 250ms
    return _ID


def _has_digit(text: str) -> bool:
    return any(char.isdecimal() for char in text)

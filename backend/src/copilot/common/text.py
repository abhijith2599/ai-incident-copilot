"""Text from outside, made safe to store and to show."""

import unicodedata

# Control, format (bidi overrides, zero-width characters) and surrogate code points.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})


def plain_text(value: str) -> str:
    """`value` on one line, without the characters that a terminal obeys or the database refuses."""
    cleaned = ("" if unicodedata.category(char) in _UNSAFE_CATEGORIES else char for char in _spaced(value))
    return " ".join("".join(cleaned).split())


def _spaced(value: str) -> str:
    return value.translate({ord(char): " " for char in "\t\n\r\v\f"})

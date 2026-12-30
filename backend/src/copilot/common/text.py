"""Text from outside, made safe to store and to show."""

import math
import unicodedata

# Control, format (bidi overrides, zero-width characters) and surrogate code points.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})


def plain_text(value: str) -> str:
    """`value` on one line, without the characters that a terminal obeys or the database refuses."""
    cleaned = ("" if unicodedata.category(char) in _UNSAFE_CATEGORIES else char for char in _spaced(value))
    return " ".join("".join(cleaned).split())


def _spaced(value: str) -> str:
    return value.translate({ord(char): " " for char in "\t\n\r\v\f"})


def is_storable(value: object) -> bool:
    """Whether Postgres takes `value`: it refuses NUL, lone surrogates and, in JSON, non-finite numbers."""
    if isinstance(value, str):
        return "\x00" not in value and not any("\ud800" <= char <= "\udfff" for char in value)
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(is_storable(item) for pair in value.items() for item in pair)
    if isinstance(value, list | tuple):
        return all(is_storable(item) for item in value)
    return True

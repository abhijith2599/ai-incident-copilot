"""Make text from logs, spans, commits and diffs safe to show to a language model.

The text stays what it is, data written by someone else; only what a reader can't see is taken out.
"""

from typing import Final

from copilot.engine.telemetry.analysis.masking import mask_code, short_line

MAX_NAME_CHARS: Final = 100
MAX_TEXT_CHARS: Final = 300


def clean_line(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    """`text` on one line, without invisible characters or secrets, cut to `limit` characters."""
    return short_line(text, limit)


def clean_name(text: object) -> str:
    """A short value, such as an operation or an error type."""
    return clean_line(str(text), MAX_NAME_CHARS)


def clean_code(text: str) -> str:
    """Source text in full, with its lines and tabs. A disputed line break becomes a visible mark."""
    return mask_code(text)

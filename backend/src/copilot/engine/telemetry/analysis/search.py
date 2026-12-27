"""Which log lines contain a search text, without telling anything about the secrets in them.

Answers are shown with secrets masked. Were the search to look at the unmasked text, a caller could guess a
secret piece by piece and read from the counts whether each guess is right.
"""

from collections.abc import Iterable, Iterator
from functools import lru_cache

from copilot.engine.telemetry.analysis.masking import mask_line, readable_line, without_last_word
from copilot.engine.telemetry.analysis.tracebacks import exception_text
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS, TRUNCATION_MARK
from copilot.engine.telemetry.models import LogRecord


def matching(records: Iterable[LogRecord], text: str | None) -> Iterator[LogRecord]:
    """The records whose message or exception contains `text`, ignoring case; all of them without a text.

    A backend may filter by the raw text first, but not count or limit before this check. The text has to be
    in the raw and in the masked version, so searching for the mask itself finds nothing in either provider.
    """
    if not text:
        return iter(records)
    needle = text.lower()
    return (record for record in records if _is_match(record, needle))


def _is_match(record: LogRecord, needle: str) -> bool:
    fields = (_whole_words(record.message), exception_text(record))
    shown = readable_line(needle)
    return any(needle in field.lower() and shown in _masked(field) for field in fields)


def _whole_words(message: str) -> str:
    """A capped message without its last word: half a secret no longer looks like one and stays unmasked."""
    if len(message) < MAX_MESSAGE_CHARS or not message.endswith(TRUNCATION_MARK):
        return message
    return without_last_word(message)


@lru_cache(maxsize=64)  # a fault repeats the same few tracebacks thousands of times
def _masked(text: str) -> str:
    return mask_line(text).lower()

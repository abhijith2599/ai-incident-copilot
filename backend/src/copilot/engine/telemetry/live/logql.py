"""LogQL stages for a `LogQuery`, and the same test in Python."""

import json
from collections import Counter
from collections.abc import Iterable
from functools import partial
from typing import Final

from copilot.engine.telemetry.analysis.search import matching
from copilot.engine.telemetry.analysis.tracebacks import EXCEPTION_ATTRIBUTE
from copilot.engine.telemetry.levels import LEVEL_ALIASES, levels_from
from copilot.engine.telemetry.models import LogLevel, LogQuery, LogRecord
from copilot.engine.telemetry.sources.loki import LEVEL_LABELS, LineFilter

PAGE_SIZE: Final = 250  # lines; with tracebacks about 2 MB, which takes Loki seconds to send
MAX_SEARCHED_LINES: Final = 5000  # a text search over more lines than this is never called complete
# Twice as many, because pages overlap: a smaller window is always read to its end. Were it cut off, the
# answer would show how many lines hold the text, also when it only stands in masked secrets.
MAX_SCANNED_LINES: Final = 2 * MAX_SEARCHED_LINES
SLIM_PAGE_SIZE: Final = 1000
# The source code quoted in a traceback says nothing to `parse_traceback` but is two thirds of an error line.
# Without it Loki answers about seven times faster.
SLIM_STAGES: Final = (
    f" | label_format {EXCEPTION_ATTRIBUTE}="
    + json.dumps(f'{{{{regexReplaceAll "(?m)^    .*\\n" .{EXCEPTION_ATTRIBUTE} ""}}}}')
    + " | drop container_id, observed_timestamp, scope_name, scope_version, severity_number, stream"
)
_HIT_LABEL: Final = "copilot_hit"


def line_filter(query: LogQuery, deadline: float | None = None) -> LineFilter:
    """The filter that returns exactly the lines a snapshot would for `query`."""
    stages = _level_stage(query.min_level) + _contains_stage(query.contains)
    return LineFilter(stages, partial(is_match, query), PAGE_SIZE, MAX_SCANNED_LINES, deadline)


def signature_filter(minimum: LogLevel, deadline: float | None = None) -> LineFilter:
    """Lines from `minimum` up, cut down to what `error_report` reads."""
    query = LogQuery(min_level=minimum)
    stages = _level_stage(minimum) + SLIM_STAGES
    return LineFilter(stages, partial(is_match, query), SLIM_PAGE_SIZE, MAX_SCANNED_LINES, deadline)


def is_too_much(counts: Counter[LogLevel]) -> bool:
    """Whether a text search over a window with these lines has to admit gaps, whatever it matched."""
    return counts.total() > MAX_SEARCHED_LINES


def is_match(query: LogQuery, record: LogRecord) -> bool:
    """Whether a line passes `query`.

    Loki has already filtered by the raw text. This check settles what only the parsed record can tell: which
    part of it the caller may see, without the text beyond the cap and without secrets.
    """
    order = list(LogLevel)
    if query.min_level and order.index(record.level) < order.index(query.min_level):
        return False
    return any(matching([record], query.contains))


def _contains_stage(text: str | None) -> str:
    """Stages that keep lines with `text` in the message or in the exception, ignoring case.

    A line filter cannot be combined with a label filter by `or`, so a template tests both. The text becomes a
    string literal of the template language and that template a string literal of LogQL, so nothing in it is
    ever read as syntax.
    """
    if not text:
        return ""
    needle = _quote(text.lower())
    template = (
        f"{{{{if or (contains {needle} (lower __line__)) "
        f"(contains {needle} (lower .{EXCEPTION_ATTRIBUTE}))}}}}1{{{{end}}}}"
    )
    return f' | label_format {_HIT_LABEL}={_quote(template)} | {_HIT_LABEL}="1" | drop {_HIT_LABEL}'


def _level_stage(minimum: LogLevel | None) -> str:
    """A stage that keeps `minimum` and above, reading the labels in the same order as the Loki client."""
    if minimum in (None, LogLevel.DEBUG):
        return ""
    wanted, known = _pattern(levels_from(minimum)), _pattern(LogLevel)
    logged, detected = LEVEL_LABELS
    choices = [f"{logged}=~{wanted}", f"({logged}!~{known} and {detected}=~{wanted})"]
    if minimum is LogLevel.INFO:
        choices.append(f"({logged}!~{known} and {detected}!~{known})")  # no level at all counts as INFO
    return f" | ({' or '.join(choices)})"


def _pattern(levels: Iterable[LogLevel]) -> str:
    canonical = {level.value for level in levels}
    spellings = sorted(canonical | {raw for raw, level in LEVEL_ALIASES.items() if level in canonical})
    return _quote(f"(?i)({'|'.join(spellings)})")


def _quote(text: str) -> str:
    """A string literal of Go, whose escapes LogQL and its templates share.

    Every escape JSON uses means the same in Go. Other characters stay as they are, because JSON would write
    those beyond U+FFFF as a pair of surrogates, which Go refuses.
    """
    return json.dumps(text, ensure_ascii=False)

"""Choose log lines that show every kind of problem in a window, however many repeats there are."""

from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping
from typing import Final

from copilot.engine.telemetry.analysis.signatures import kind_of, stable_order
from copilot.engine.telemetry.evidence import LogExamples
from copilot.engine.telemetry.levels import levels_from
from copilot.engine.telemetry.models import LogLevel, LogRecord

_WORST_FIRST: Final = levels_from(LogLevel.DEBUG)[::-1]


class _Kind:
    """The oldest lines of one kind; at most twice as many as needed are held while reading."""

    def __init__(self, keep: int) -> None:
        self.count = 0
        self._keep = keep
        self._oldest: list[LogRecord] = []

    def add(self, record: LogRecord) -> None:
        self.count += 1
        self._oldest.append(record)
        if len(self._oldest) >= 2 * self._keep:
            self._oldest = self.oldest()

    def oldest(self) -> list[LogRecord]:
        return sorted(self._oldest, key=stable_order)[: self._keep]


def pick_examples(
    records: Iterable[LogRecord], limit: int, lines_by_level: Mapping[LogLevel, int]
) -> LogExamples:
    """Up to `limit` of `records`, which may come in any order.

    The first line of every kind, then the second of every kind, and so on. Among kinds the worst level goes
    first, then the most frequent: a flood of odd lines must not push out the failure that keeps happening.
    """
    kinds: dict[Hashable, _Kind] = defaultdict(lambda: _Kind(limit))
    for record in records:
        kinds[kind_of(record)].add(record)
    groups = sorted(
        ((kind.count, kind.oldest()) for kind in kinds.values()),
        key=lambda group: (_WORST_FIRST.index(group[1][0].level), -group[0], stable_order(group[1][0])),
    )
    ranked = [
        (turn, index, line) for index, (_, lines) in enumerate(groups) for turn, line in enumerate(lines)
    ]
    ranked.sort(key=lambda entry: entry[:2])
    return LogExamples(
        lines=[line for _, _, line in ranked[:limit]],
        matched=sum(count for count, _ in groups),
        kinds=len(groups),
        lines_by_level={level: lines_by_level.get(level, 0) for level in LogLevel},
    )

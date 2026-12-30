"""What both run stores refuse, so that the one in memory cannot accept what the database would not."""

from collections.abc import Sequence
from typing import Final

from copilot.common.text import is_storable
from copilot.engine.agent.contracts import REPORTED, Evidence, RunReport, RunStatus, RunStop

UNSTORABLE: Final = "a NUL, half a character or an infinite number cannot be stored"
NOT_RUNNING: Final = "there is no such run, or it is not running"
EXISTS: Final = "this run exists already"
MISFIT: Final = "the status does not fit to the report and the stop"
_STOPPED: Final = frozenset({RunStatus.DEFERRED, RunStatus.FAILED})


def check_evidence(items: Sequence[Evidence]) -> None:
    """Raise `ValueError` for an answer that the database would refuse."""
    if not all(is_storable([item.text, item.request.arguments]) for item in items):
        raise ValueError(UNSTORABLE)


def check_end(status: RunStatus, report: RunReport | None, stop: RunStop | None) -> None:
    """Raise `ValueError` unless a run can end like this."""
    fits = (
        status is not RunStatus.RUNNING
        and (report is not None) == (status in REPORTED)
        and (stop is not None) == (status in _STOPPED)
        and (report is None or report.status is status)
        and (stop is None or stop.retry_at is None or status is RunStatus.DEFERRED)
    )
    if not fits:
        raise ValueError(MISFIT)
    if report is not None and not is_storable(report.model_dump(mode="python")):
        raise ValueError(UNSTORABLE)

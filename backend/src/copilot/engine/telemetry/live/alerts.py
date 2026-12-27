"""Alerts of a window: those Alertmanager holds, and those it has forgotten."""

import asyncio
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Final

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.limits import MAX_WINDOW, MIN_STEP_S
from copilot.engine.telemetry.live.reading import stopping
from copilot.engine.telemetry.models import Alert, TimeWindow, UnavailableReason
from copilot.engine.telemetry.sources import TelemetrySourceError, TelemetrySources
from copilot.engine.telemetry.sources.alertmanager import NAME_LABEL
from copilot.engine.telemetry.sources.prometheus import FiringAlert
from copilot.engine.telemetry.sources.timestamps import EPOCH

_STEP: Final = timedelta(seconds=MIN_STEP_S)
_LOOK_AHEAD: Final = timedelta(hours=24)  # keeps the query below the 11,000 points Prometheus allows
_FNV_OFFSET: Final = 0xCBF29CE484222325
_FNV_PRIME: Final = 0x100000001B3

log = get_logger(__name__)


async def read_alerts(
    sources: TelemetrySources, window: TimeWindow, now: datetime, deadline: float
) -> tuple[list[Alert], bool]:
    """The alerts around `window`, and whether resolved ones are missing.

    Alertmanager forgets an alert once it is resolved, so those come from what Prometheus recorded:
    `starts_at` and `ends_at` are then up to `MIN_STEP_S` late, and one that began more than `MAX_WINDOW`
    before the window is shown from there. Raises `TelemetrySourceError` without Alertmanager.
    """
    start = align_up(window.start - MAX_WINDOW)
    end = min(now, window.end + _LOOK_AHEAD)
    asking = asyncio.create_task(_history(sources, start, end, deadline))
    async with stopping([asking]):
        current = await sources.alertmanager.current()
        history = await asking
    if history is None and not current:
        raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
    past = [alert for fired in history or [] for alert in _to_alerts(fired, end)]
    return [*current, *(alert for alert in past if not _is_listed(alert, current))], history is None


def align_up(moment: datetime) -> datetime:
    """The first full step at or after `moment`, so that every call reads a series at the same times."""
    return EPOCH - (EPOCH - moment) // _STEP * _STEP


def fingerprint(labels: Mapping[str, str]) -> str:
    """The id Alertmanager gives an alert: the FNV-1a hash of its sorted labels."""
    value = _FNV_OFFSET
    for text in (part for name in sorted(labels) for part in (name, labels[name])):
        for byte in (*text.encode(), 0xFF):
            value = (value ^ byte) * _FNV_PRIME % 2**64
    return f"{value:016x}"


async def _history(
    sources: TelemetrySources, start: datetime, end: datetime, deadline: float
) -> list[FiringAlert] | None:
    try:
        async with asyncio.timeout_at(deadline):
            return await sources.prometheus.firing(start, end)
    except (TelemetrySourceError, TimeoutError) as exc:
        log.warning("alert_history_missing", reason=type(exc).__name__)
        return None


def _to_alerts(fired: FiringAlert, end: datetime) -> list[Alert]:
    """One alert for every unbroken run of samples; a run that reaches `end` is still firing."""
    breaks = [index for index, (a, b) in enumerate(pairwise(fired.times), 1) if b - a > _STEP]
    runs = [fired.times[i:j] for i, j in pairwise([0, *breaks, len(fired.times)])]
    return [_to_alert(fired.labels, run[0], run[-1] + _STEP, end) for run in runs if run]


def _to_alert(labels: dict[str, str], start: datetime, stop: datetime, end: datetime) -> Alert:
    is_over = stop <= end
    return Alert(
        fingerprint=fingerprint(labels),
        name=labels.get(NAME_LABEL, ""),
        status="resolved" if is_over else "firing",
        starts_at=start,
        ends_at=stop if is_over else None,
        labels=labels,
    )


def _is_listed(alert: Alert, current: Iterable[Alert]) -> bool:
    """Whether Alertmanager, whose times are exact, lists the same firing."""
    return any(
        alert.labels == listed.labels and (alert.ends_at is None or alert.ends_at > listed.starts_at)
        for listed in current
    )

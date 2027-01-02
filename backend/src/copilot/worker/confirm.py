"""Asks Prometheus whether an alert of an incident is really firing, before a model is asked anything."""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Final, NamedTuple

from copilot.core.logging import get_logger
from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.telemetry.limits import MIN_STEP_S
from copilot.engine.telemetry.sources import TelemetrySourceError
from copilot.engine.telemetry.sources.alertmanager import NAME_LABEL
from copilot.engine.telemetry.sources.prometheus import FiringAlert
from copilot.worker.constants import (
    DATA_LAG,
    LOOK_AGAIN_S,
    LOOKS_FOR_AN_ALERT,
    PROMETHEUS_AGAIN_S,
    PROMETHEUS_TRIES,
)
from copilot.worker.parts import FiringAlerts, WorkerParts

_STEP: Final = timedelta(seconds=MIN_STEP_S)
_MAX_BACK: Final = timedelta(hours=1)
# Prometheus writes a sample every 15 s, and Alertmanager's start is the time of the first evaluation.
_IS_NOW: Final = 2 * _STEP
_SAME_START: Final = timedelta(seconds=60)
log = get_logger(__name__)


class _Fired(NamedTuple):
    began: datetime
    is_older: bool  # it began before the time that was looked at


async def confirmed_alert(
    parts: WorkerParts, known: Sequence[AlertFacts], preferred: AlertFacts
) -> AlertFacts | None:
    """The alert to run for: `preferred` if it is firing, otherwise another one of the incident.

    None after `LOOKS_FOR_AN_ALERT` looks at which none of them was firing.

    Raises:
        TelemetrySourceError: Prometheus did not answer for half a minute, so nobody knows.
    """
    for look in range(LOOKS_FOR_AN_ALERT):
        if look:
            await asyncio.sleep(LOOK_AGAIN_S)
        now = parts.clock()
        fired = await _firing(parts.alerts, known, now)
        if (alert := choose(known, preferred, fired, now)) is not None:
            return alert
    return None


async def _firing(alerts: FiringAlerts, known: Sequence[AlertFacts], now: datetime) -> dict[str, _Fired]:
    earliest = min(alert.starts_at for alert in known)
    start = min(max(earliest - _SAME_START, now - _MAX_BACK), now - _IS_NOW)
    for tried in range(1, PROMETHEUS_TRIES + 1):
        try:
            return firing_now(await alerts.firing(start, now), known, start, now)
        except TelemetrySourceError:
            if tried == PROMETHEUS_TRIES:
                raise
            await asyncio.sleep(PROMETHEUS_AGAIN_S)
    raise AssertionError("unreachable")


def firing_now(
    fired: Iterable[FiringAlert], known: Sequence[AlertFacts], start: datetime, now: datetime
) -> dict[str, _Fired]:
    """When each alert of these services began that is firing at `now`, by its name."""
    services = {alert.service for alert in known}
    found = {}
    for alert in fired:
        is_ours = alert.labels.get("service") in services
        if not is_ours or not alert.times or now - alert.times[-1] >= _IS_NOW:
            continue
        began = alert.times[0]
        for before, after in pairwise(alert.times):
            if after - before > _STEP:
                began = after
        found[alert.labels.get(NAME_LABEL, "")] = _Fired(began, began - start < _STEP)
    return found


def choose(
    known: Sequence[AlertFacts], preferred: AlertFacts, fired: Mapping[str, _Fired], now: datetime
) -> AlertFacts | None:
    """The known alert whose start fits best to what Prometheus saw.

    A notification can be forged. If it has the name of a real alert, the real one is taken for the run, and
    a start that fits badly is still better than no run about a shop that really fails.
    """
    usable = [alert for alert in known if alert.name in fired and alert.starts_at < now - DATA_LAG]
    return min(
        usable,
        key=lambda alert: (_misfit(alert.starts_at, fired[alert.name]), alert != preferred),
        default=None,
    )


def _misfit(starts_at: datetime, fired: _Fired) -> timedelta:
    distance = abs(starts_at - fired.began)
    fits = distance <= _SAME_START or (fired.is_older and starts_at < fired.began)
    return timedelta() if fits else distance

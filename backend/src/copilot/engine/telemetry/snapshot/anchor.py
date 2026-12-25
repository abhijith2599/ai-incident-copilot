"""Decide which moment a snapshot is centred on.

It is the start of the gateway alert, never the injection time: a window centred on the injection would tell
the agent when the fault began, and an on-call engineer knows only when the alert fired.
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Final

from copilot.core.logging import get_logger
from copilot.engine.telemetry.models import Alert, IncidentId
from copilot.engine.telemetry.snapshot.errors import StartConflictError, StartUnknownError

SYMPTOM_SERVICE: Final = "gateway"
SERVICE_LABEL: Final = "service"
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"

log = get_logger(__name__)


def hour_of(incident_id: IncidentId) -> datetime:
    """The UTC hour stamped in the id.

    Raises:
        ValueError: the stamp is not a date or not a full hour; a finer one would reveal the injection time.
    """
    stamp = datetime.strptime(incident_id.split("-")[1], _STAMP_FORMAT).replace(tzinfo=UTC)
    if stamp.minute or stamp.second:
        raise ValueError("the time in the incident id must be a full UTC hour")
    return stamp


def resolve_start(alerts: Iterable[Alert] | None, since: datetime, override: datetime | None) -> datetime:
    """Start of the earliest gateway alert that has been firing since `since` or later.

    Args:
        alerts: what Alertmanager holds, or None when it could not be read.
        since: ignores alerts of an earlier incident. It may be the injection time, so it is never logged.
        override: the start to use when there is no such alert.

    Raises:
        StartConflictError: there is an alert and an override.
        StartUnknownError: there is neither.
    """
    anchor = _first_gateway_alert(alerts or [], since)
    if anchor is not None:
        if override is not None:
            raise StartConflictError
        log.info(
            "snapshot_anchored_on_alert",
            alert=anchor.name,
            fingerprint=anchor.fingerprint,
            started_at=anchor.starts_at.isoformat(),
        )
        return anchor.starts_at
    if override is not None:
        log.warning("snapshot_start_overridden", started_at=override.isoformat())
        return override
    if alerts is None:
        raise StartUnknownError(
            "Alertmanager is unreachable; pass the first symptom's time with --started-at."
        )
    raise StartUnknownError


def _first_gateway_alert(alerts: Iterable[Alert], since: datetime) -> Alert | None:
    candidates = (
        alert
        for alert in alerts
        if alert.status == "firing"
        and alert.labels.get(SERVICE_LABEL) == SYMPTOM_SERVICE
        and alert.starts_at >= since
    )
    return min(candidates, key=lambda alert: alert.starts_at, default=None)

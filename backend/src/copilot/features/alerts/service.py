"""From a notification to an incident, its alerts and at most one waiting run."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.core.db import transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.actions import PROPOSAL_LIFETIME
from copilot.engine.agent.contracts import AlertFacts
from copilot.engine.incidents import (
    AlertEnded,
    AlertJoined,
    AlertKey,
    AlertNotice,
    EventLog,
    IncidentOpened,
    JobTrigger,
    NewJob,
    RunQueued,
)
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.features.alerts.constants import (
    GATEWAY,
    KNOWN_ALERTS,
    MAX_AGE,
    MAX_AHEAD,
    START_AFTER,
    WORTH_QUEUEING,
    WORTHLESS_AFTER,
)
from copilot.features.alerts.repository import AlertRepository
from copilot.features.alerts.schemas import Notification, NotificationRead, NotifiedAlert

# Gives the event log that works in the given transaction.
EventLogFactory = Callable[[AsyncSession], EventLog]
_TRIES: Final = 5
log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AlertParts:
    """What the webhook works with."""

    sessions: async_sessionmaker[AsyncSession]
    events: EventLogFactory
    runs_enabled: bool


class _IncidentClosedError(Exception):
    """It was closed while an alert joined it, so nothing is stored and the alert opens a new one."""


class _KnownAlertError(Exception):
    """Another notification of the same alert was faster, so nothing is stored."""


async def take_notification(parts: AlertParts, notification: Notification) -> NotificationRead:
    """Store every alert that is ours, each in a transaction of its own.

    Raises:
        DatabaseLostError: Alertmanager will send all of it again; what is stored already has no effect then.
    """
    taken = 0
    for alert in notification.alerts:
        notice = read_notice(alert)
        if notice is not None and await _take(parts, notice):
            taken += 1
    return NotificationRead(taken=taken, left_out=len(notification.alerts) - taken)


def read_notice(alert: NotifiedAlert) -> AlertNotice | None:
    """The alert with nothing in it but what is known, or None if it is not one of ours."""
    known = KNOWN_ALERTS.get(name := alert.labels.get("alertname", ""))
    if known is None or alert.labels.get("service") != GATEWAY:
        log.warning("alert_left_out", reason="unknown")
        return None
    try:
        return AlertNotice(
            key=AlertKey(fingerprint=alert.fingerprint, starts_at=alert.starts_at),
            alert=AlertFacts(
                name=name,
                service=GATEWAY,
                symptom=known.symptom,
                severity=known.severity,
                starts_at=alert.starts_at,
            ),
            ends_at=alert.ends_at if alert.status == "resolved" else None,
        )
    except ValidationError:
        log.warning("alert_left_out", reason="malformed")
        return None


async def _take(parts: AlertParts, notice: AlertNotice) -> bool:
    for _ in range(_TRIES):
        try:
            async with transaction(parts.sessions) as session:
                rows, events = AlertRepository(session), parts.events(session)
                now = await rows.now()
                if max(notice.key.starts_at, notice.ends_at or notice.key.starts_at) > now + MAX_AHEAD:
                    log.warning("alert_left_out", reason="future")
                    return False
                if notice.key.starts_at < now - MAX_AGE:
                    log.warning("alert_left_out", reason="old")
                    return False
                if notice.ends_at is not None:
                    return await _end(rows, events, notice, notice.ends_at)
                if not await rows.knows(notice.key):
                    job = await _join(rows, PostgresJobQueue(session), notice, now, parts.runs_enabled)
                    await _tell(rows, events, notice, job)
                return True
        except _KnownAlertError:
            return True
        except _IncidentClosedError:
            continue
    log.error("alert_not_stored", reason="its incident is closed again and again")
    raise DatabaseLostError  # an answer that makes Alertmanager try again


@dataclass(frozen=True, slots=True)
class _Joined:
    incident_id: UUID
    is_new: bool
    after_action: bool
    job: NewJob | None
    job_id: UUID | None


async def _join(
    rows: AlertRepository, queue: PostgresJobQueue, notice: AlertNotice, now: datetime, runs_enabled: bool
) -> _Joined:
    """The incident, the alert and the job, in the order of the locks. The events come after all of them."""
    incident_id, is_new = await rows.open_incident(notice.alert.service)
    if incident_id is None:
        raise _IncidentClosedError
    after_action = await rows.follows_an_action(notice.key.starts_at)
    if not await rows.add_alert(incident_id, notice, after_action=after_action):
        raise _KnownAlertError
    job, job_id = _job(incident_id, notice), None
    # A new run would withdraw the options of the last one while a person still decides about them.
    is_wanted = runs_enabled and not after_action and job.expires_at > now + WORTH_QUEUEING
    if is_wanted and not await rows.has_run(incident_id, PROPOSAL_LIFETIME):
        job_id = await queue.enqueue(job)
    return _Joined(incident_id, is_new, after_action, job if job_id else None, job_id)


def _job(incident_id: UUID, notice: AlertNotice) -> NewJob:
    began = notice.key.starts_at
    return NewJob(
        incident_id=incident_id,
        alert=notice.key,
        trigger=JobTrigger.ALERT,
        not_before=began + START_AFTER,
        expires_at=began + WORTHLESS_AFTER,
    )


async def _tell(rows: AlertRepository, events: EventLog, notice: AlertNotice, joined: _Joined) -> None:
    if joined.is_new:
        await events.append(joined.incident_id, IncidentOpened(service=notice.alert.service))
    await events.append(joined.incident_id, AlertJoined(alert=notice.alert, after_action=joined.after_action))
    if joined.job is not None and joined.job_id is not None:
        queued = RunQueued(
            job_id=joined.job_id,
            trigger=joined.job.trigger,
            requested_by=None,
            not_before=joined.job.not_before,
            expires_at=joined.job.expires_at,
        )
        await events.append(joined.incident_id, queued)
    if not await rows.is_open(joined.incident_id):
        raise _IncidentClosedError


async def _end(rows: AlertRepository, events: EventLog, notice: AlertNotice, ends_at: datetime) -> bool:
    """Only note it: anybody with the token can say so. The worker looks at the shop itself."""
    incident_id = await rows.end_alert(notice.key, ends_at)
    if incident_id is None:
        return await rows.knows(notice.key)
    ended = AlertEnded(name=notice.alert.name, starts_at=notice.key.starts_at, ends_at=ends_at)
    await events.append(incident_id, ended)
    return True

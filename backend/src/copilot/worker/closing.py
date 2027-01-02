"""Closes an incident when the shop was measured to work again, whoever or whatever repaired it."""

from collections import Counter
from uuid import UUID

from copilot.core.db import transaction
from copilot.core.logging import get_logger
from copilot.engine.incidents import IncidentStatus
from copilot.engine.telemetry.health import HealthState
from copilot.worker.constants import HEALTHY_LOOKS, LOOK_BACK
from copilot.worker.parts import WorkerParts
from copilot.worker.queries import (
    close_incident,
    is_open,
    is_unproven,
    known_alerts,
    lock_incident,
    open_incidents,
)

GATEWAY = "gateway"  # what `Health` measures
log = get_logger(__name__)


class IncidentWatch:
    """Counts healthy looks in a row. Everything else starts the count again.

    Also a look without an answer does, because too little traffic or no Prometheus proves nothing: such an
    incident stays open. So does a new alert, and a restart of the worker, which forgets the count.
    """

    def __init__(self, parts: WorkerParts) -> None:
        """Nothing was seen yet."""
        self._parts = parts
        self._healthy: Counter[tuple[UUID, int]] = Counter()  # by incident and the number of its alerts

    async def look(self) -> None:
        """Look once. Prometheus is asked only while an incident is open.

        Raises:
            DatabaseLostError: The count is kept for the next look.
        """
        async with transaction(self._parts.sessions) as session:
            rows = await open_incidents(session)
        watched = {(incident_id, alerts) for incident_id, service, alerts in rows if service == GATEWAY}
        if not watched:
            self._healthy.clear()
            return
        health = await self._parts.health.worst_route(self._parts.clock() - LOOK_BACK)
        if health.state is not HealthState.HEALTHY:
            self._healthy.clear()
            return
        self._healthy = Counter({key: self._healthy[key] + 1 for key in watched})
        for (incident_id, alerts), looks in self._healthy.items():
            if looks >= HEALTHY_LOOKS:
                await self._close(incident_id, alerts)

    async def _close(self, incident_id: UUID, alerts: int) -> None:
        async with transaction(self._parts.sessions) as session:
            await lock_incident(session, incident_id)
            has_new_alert = len(await known_alerts(session, incident_id)) != alerts
            if has_new_alert or not await is_open(session, incident_id):
                return
            if await is_unproven(session, incident_id):
                return  # the job that waits will find out whether there ever was an alert
            events = self._parts.events(session)
            await close_incident(session, events, incident_id, IncidentStatus.RESOLVED)
        log.info("incident_closed", incident_id=str(incident_id))

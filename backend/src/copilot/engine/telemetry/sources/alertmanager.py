"""Alerts currently held by Alertmanager."""

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Final

import httpx
from pydantic import AwareDatetime, BaseModel, Field, RootModel

from copilot.engine.telemetry.models import Alert, TimeWindow
from copilot.engine.telemetry.sources.http import HttpBackend
from copilot.engine.telemetry.sources.timestamps import EPOCH, utc_now

ALERTS_PATH: Final = "/api/v2/alerts"
NAME_LABEL: Final = "alertname"


class _Alert(BaseModel):
    fingerprint: str
    labels: dict[str, str]
    starts_at: AwareDatetime = Field(alias="startsAt")
    ends_at: AwareDatetime = Field(alias="endsAt")


class _Response(RootModel[list[_Alert]]):
    pass


class AlertmanagerSource:
    """Client for the Alertmanager v2 API.

    Alertmanager stops listing an alert once it resolves, so ask while the incident is still open.
    """

    def __init__(
        self, client: httpx.AsyncClient, base_url: str, clock: Callable[[], datetime] = utc_now
    ) -> None:
        """Use `client` for every request to `base_url`; `clock` decides whether an alert has ended."""
        self._backend = HttpBackend("alertmanager", client, base_url)
        self._clock = clock

    async def current(self) -> list[Alert]:
        """Every alert Alertmanager holds, oldest first."""
        response = await self._backend.get(ALERTS_PATH, {"active": "true"}, _Response)
        now = self._clock()
        return [_to_alert(alert, now) for alert in sorted(response.root, key=lambda alert: alert.starts_at)]

    async def alerts(self, window: TimeWindow) -> list[Alert]:
        """Alerts that started in `window` (end exclusive), oldest first."""
        return started_in(await self.current(), window)


def started_in(alerts: Iterable[Alert], window: TimeWindow) -> list[Alert]:
    """The alerts that started in `window` (end exclusive)."""
    return [alert for alert in alerts if window.start <= alert.starts_at < window.end]


def _to_alert(alert: _Alert, now: datetime) -> Alert:
    # A firing alert carries a future end (its expiry if Prometheus goes silent) or Go's zero time.
    resolved = EPOCH < alert.ends_at <= now
    return Alert(
        fingerprint=alert.fingerprint,
        name=alert.labels.get(NAME_LABEL, ""),
        status="resolved" if resolved else "firing",
        starts_at=alert.starts_at,
        ends_at=alert.ends_at if resolved else None,
        labels=alert.labels,
    )

"""Puts the executor together from its settings."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import httpx

from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import create_database, require_login
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.telemetry.sources import PrometheusHealth, PrometheusSource
from copilot.engine.telemetry.sources.errors import TelemetrySourceError
from copilot.engine.telemetry.sources.timestamps import utc_now
from copilot.executor.journal import Journal, PostgresJournal
from copilot.executor.preview import preview
from copilot.executor.process import Executor
from copilot.executor.recovery import AlertCheck, HealthAt, RecoveryWatch
from copilot.executor.runner import ActionRunner, LockedShop
from copilot.executor.settings import ExecutorSettings

# Shorter than the time after which the api calls the executor off.
DATABASE_TIMEOUT_S: Final = 10.0
PROMETHEUS_TIMEOUT_S: Final = 5.0
_ALERT_LOOKBACK: Final = timedelta(seconds=30)  # rules are evaluated every 15 s


@dataclass(frozen=True, slots=True)
class Parts:
    """The executor before it starts."""

    journal: Journal
    shop: LockedShop
    health_at: HealthAt
    alert_fires: AlertCheck
    clock: Callable[[], datetime] = utc_now

    def executor(self) -> Executor:
        """The one that acts."""
        watch = RecoveryWatch(self.journal, self.health_at, self.clock, self.alert_fires)
        return Executor(self.journal, self.shop, self._runner(), watch)

    async def preview(self) -> str:
        """What it would do now, without storing or changing anything."""
        return await preview(self.journal, self.shop, self._runner())

    def _runner(self) -> ActionRunner:
        return ActionRunner(self.journal, self.shop, self.health_at, self.clock)


@asynccontextmanager
async def connected(settings: ExecutorSettings, shop: LockedShop) -> AsyncIterator[Parts]:
    """The parts on the real database and Prometheus, closed at the end.

    Raises:
        WrongDatabaseLoginError: The database knows this process as somebody else.
        DatabaseLostError: The database does not answer.
        LoginMissingError: The login was not set up.
    """
    database = create_database(settings, timeout_s=DATABASE_TIMEOUT_S)
    try:
        await require_login(database, DatabaseLogin.EXECUTOR)
        # A proxy from the environment of the shell has no business between two programs of one machine.
        async with httpx.AsyncClient(timeout=PROMETHEUS_TIMEOUT_S, trust_env=False) as client:
            prometheus = PrometheusSource(client, str(settings.prometheus_url))
            yield Parts(
                journal=PostgresJournal(database.sessions, PostgresEventLog),
                shop=shop,
                health_at=lambda at: PrometheusHealth(prometheus, clock=lambda: at),
                alert_fires=lambda: _alert_fires(prometheus),
            )
    finally:
        await database.close()


async def _alert_fires(prometheus: PrometheusSource) -> bool | None:
    """Whether an alert of the gateway fires; None when Prometheus does not say."""
    now = utc_now()
    try:
        alerts = await prometheus.firing(now - _ALERT_LOOKBACK, now)
    except TelemetrySourceError:
        return None
    return any(alert.labels.get("service") == "gateway" for alert in alerts)

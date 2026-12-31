"""Puts the real parts of the worker together."""

import os
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.commands.parts import OpenChat, gateway_chat, parts_on
from copilot.core.config import Settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, require_login
from copilot.core.logging import get_logger
from copilot.engine.actions import ProposalStore
from copilot.engine.incidents import EventLog
from copilot.engine.telemetry.sources import PrometheusHealth, PrometheusSource
from copilot.worker.constants import DATABASE_SECONDS
from copilot.worker.liveness import beat
from copilot.worker.messages import NotWiredError
from copilot.worker.parts import MakeOffer, WorkerParts
from copilot.worker.service import Worker

_MAX_NAME = 64  # of the column `run_jobs.lease_owner`
log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Stores:
    """The parts that are written beside the worker."""

    events: Callable[[AsyncSession], EventLog]
    proposals: Callable[[AsyncSession], ProposalStore]
    make_offer: MakeOffer


type OpenStores = Callable[[Settings, Database], Stores]


def open_stores(settings: Settings, database: Database) -> Stores:
    """The event log, the proposal store and the options.

    Raises:
        NotWiredError: They are merged later, and connected here.
    """
    raise NotWiredError


@asynccontextmanager
async def open_worker(
    settings: Settings, *, stores: OpenStores = open_stores, open_chat: OpenChat = gateway_chat
) -> AsyncIterator[Worker]:
    """The worker of this process. The arguments besides `settings` replace parts in tests.

    Raises:
        AppError: It cannot start: the wrong database login, no database, or a part is missing.
    """
    database = create_database(settings, timeout_s=DATABASE_SECONDS)
    try:
        await require_login(database, DatabaseLogin.WORKER, allow_owner=settings.dev_allow_database_owner)
        others = stores(settings, database)
        async with httpx.AsyncClient(timeout=settings.telemetry_timeout_s) as client:
            prometheus = PrometheusSource(client, str(settings.prometheus_url))
            parts = WorkerParts(
                sessions=database.sessions,
                events=others.events,
                proposals=others.proposals,
                make_offer=others.make_offer,
                alerts=prometheus,
                health=PrometheusHealth(prometheus),
                open_run=partial(parts_on, database, settings, open_chat=open_chat),
                cooldown=timedelta(minutes=settings.run_cooldown_minutes),
                max_runs_per_day=settings.max_runs_per_day,
            )
            yield Worker(
                parts,
                _name(),
                beat=partial(beat, settings.worker_alive_file),
                runs_enabled=settings.runs_enabled,
            )
    finally:
        await database.close()


def _name() -> str:
    """This process, also beside a second one on the same computer."""
    return f"{socket.gethostname()[: _MAX_NAME - 12]}:{os.getpid()}"

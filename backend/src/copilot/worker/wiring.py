"""Puts the real parts of the worker together."""

import os
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from functools import partial

import httpx

from copilot.commands.parts import OpenChat, gateway_chat, parts_on
from copilot.core.config import Settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import create_database, require_login
from copilot.engine.actions.postgres import PostgresProposalStore
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.telemetry.sources import PrometheusHealth, PrometheusSource
from copilot.engine.tracing import LangfuseSink
from copilot.worker.constants import DATABASE_SECONDS
from copilot.worker.liveness import beat
from copilot.worker.offering import open_offers
from copilot.worker.parts import WorkerParts
from copilot.worker.service import Worker

_MAX_NAME = 64  # of the column `run_jobs.lease_owner`


@asynccontextmanager
async def open_worker(settings: Settings, *, open_chat: OpenChat = gateway_chat) -> AsyncIterator[Worker]:
    """The worker of this process.

    Raises:
        AppError: It cannot start: the wrong database login or no database.
    """
    database = create_database(settings, timeout_s=DATABASE_SECONDS)
    try:
        await require_login(database, DatabaseLogin.WORKER, allow_owner=settings.dev_allow_database_owner)
        async with (
            httpx.AsyncClient(timeout=settings.telemetry_timeout_s) as client,
            open_offers(settings, database) as make_offer,
        ):
            prometheus = PrometheusSource(client, str(settings.prometheus_url))
            parts = WorkerParts(
                sessions=database.sessions,
                events=PostgresEventLog,
                proposals=PostgresProposalStore,
                make_offer=make_offer,
                alerts=prometheus,
                health=PrometheusHealth(prometheus),
                open_run=partial(parts_on, database, settings, open_chat=open_chat),
                cooldown=timedelta(minutes=settings.run_cooldown_minutes),
                max_runs_per_day=settings.max_runs_per_day,
                traces=_traces(settings, client),
            )
            yield Worker(
                parts,
                _name(),
                beat=partial(beat, settings.worker_alive_file),
                runs_enabled=settings.runs_enabled,
            )
    finally:
        await database.close()


def _traces(settings: Settings, client: httpx.AsyncClient) -> LangfuseSink | None:
    public, secret = settings.langfuse_public_key, settings.langfuse_secret_key
    if public is None or secret is None:
        return None
    return LangfuseSink(client, str(settings.langfuse_host), public, secret)


def _name() -> str:
    """This process, also beside a second one on the same computer."""
    return f"{socket.gethostname()[: _MAX_NAME - 12]}:{os.getpid()}"

"""The real api on a port of its own, in the database as `copilot_api`, with a token of each role."""

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import uvicorn

from copilot.core.config import Settings, get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, transaction
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.features.access import ApiRole
from copilot.features.access.service import create_token
from copilot.features.incidents import JobQueueFactory
from copilot.main import create_app
from tests.integration.postgres.logins import database_as


@dataclass(frozen=True, slots=True)
class Api:
    url: str
    owner: Database
    viewer: str
    responder: str

    def client(self, token: str | None = None, **options: Any) -> httpx.AsyncClient:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        headers |= options.pop("headers", {})
        return httpx.AsyncClient(base_url=f"{self.url}/api/v1", headers=headers, timeout=20, **options)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


async def add_token(
    owner: Database, name: str, role: ApiRole, lifetime: timedelta = timedelta(days=1)
) -> str:
    async with transaction(owner.sessions) as session:
        return (await create_token(session, name, role, lifetime)).secret


@asynccontextmanager
async def running_api(queue: JobQueueFactory = PostgresJobQueue) -> AsyncIterator[Api]:
    port = _free_port()
    owner = create_database(get_settings())
    viewer = await add_token(owner, "watcher", ApiRole.VIEWER)
    responder = await add_token(owner, "on-call", ApiRole.RESPONDER)
    async with database_as(DatabaseLogin.API) as database:
        app = create_app(Settings(api_port=port), database=database, job_queue=queue)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_config=None,
                lifespan="on",
                timeout_graceful_shutdown=1,
            )
        )
        serving = asyncio.create_task(server.serve())
        while not server.started:
            assert not serving.done(), "the api did not start"
            await asyncio.sleep(0.01)
        try:
            yield Api(f"http://127.0.0.1:{port}", owner, viewer, responder)
        finally:
            server.should_exit = True
            await serving
            await owner.close()

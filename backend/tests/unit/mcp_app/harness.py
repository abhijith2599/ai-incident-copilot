"""The served app over ASGI: real tokens, policy and tools on the fixture snapshot, audit log in memory."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import anyio
import httpx2
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette

from copilot.core.config import Settings
from copilot.engine.mcp_server.audit import InMemoryAuditLog
from copilot.engine.mcp_server.auth import ensure_key_pair, mint_token
from copilot.engine.mcp_server.contracts import Caller, Role
from copilot.mcp_app import AuditStore, create_mcp_app

BASE = "http://127.0.0.1:8100"
URL = f"{BASE}/mcp"
SNAPSHOTS = Path(__file__).resolve().parents[2] / "fixtures" / "snapshots"
INCIDENT = "inc-20261201T100000Z-0a1b2c"
SNAPSHOT_SCOPE = f"snapshot:{INCIDENT}"
WINDOW = {"start": "2026-12-01T10:00:00Z", "end": "2026-12-01T10:10:00Z"}


def settings_in(directory: Path, **changes: Any) -> Settings:
    """Settings whose key pair lives in `directory`; `changes` replace any field."""
    values: dict[str, Any] = {  # Any: one value per settings field
        "mcp_private_key_file": directory / "private.pem",
        "mcp_public_key_file": directory / "public.pem",
        "snapshot_dir": SNAPSHOTS,
    }
    settings = Settings(**(values | changes))
    ensure_key_pair(directory / "private.pem", directory / "public.pem")
    return settings


class Store:
    """An in-memory audit store that notes whether it was checked and closed."""

    def __init__(self, check: Callable[[], Awaitable[None]] = anyio.lowlevel.checkpoint) -> None:
        self.log = InMemoryAuditLog()
        self.check = check
        self.closed = False

    async def _close(self) -> None:
        await anyio.lowlevel.checkpoint()
        self.closed = True

    def as_store(self) -> AuditStore:
        return AuditStore(self.log, self.check, self._close)


@dataclass
class Served:
    app: Starlette
    store: Store
    signer: Ed25519PrivateKey

    def token(self, role: Role = Role.AGENT, scope: str = SNAPSHOT_SCOPE, subject: str = "") -> str:
        caller = Caller(subject=subject or role.value, role=role, scope=scope, jti=uuid4().hex)
        return mint_token(self.signer, caller, timedelta(minutes=5))

    @asynccontextmanager
    async def http(self, bearer: str | None = None) -> AsyncIterator[httpx2.AsyncClient]:
        headers = {"authorization": f"Bearer {bearer}"} if bearer else {}
        transport = httpx2.ASGITransport(app=self.app)
        async with httpx2.AsyncClient(transport=transport, base_url=BASE, headers=headers) as http:
            yield http

    @asynccontextmanager
    async def client(self, bearer: str) -> AsyncIterator[Client]:
        async with (
            self.http(bearer) as http,
            Client(streamable_http_client(URL, http_client=http)) as client,
        ):
            yield client

    async def ask(self, tool: str, arguments: dict[str, Any], scope: str = SNAPSHOT_SCOPE) -> dict[str, Any]:
        """Call a tool as the agent; return the parsed answer."""
        async with self.client(self.token(scope=scope)) as client:
            result = await client.call_tool(tool, arguments)
        block = result.content[0]  # the second block is the evidence id
        assert block.type == "text"
        answer: dict[str, Any] = json.loads(block.text)
        return answer


@asynccontextmanager
async def serve(directory: Path, store: Store | None = None, **changes: Any) -> AsyncIterator[Served]:
    """Run the app, lifespan included, for one test."""
    settings = settings_in(directory, **changes)
    store = store or Store()
    app = create_mcp_app(settings, store.as_store())
    key = ensure_key_pair(settings.mcp_private_key_file, settings.mcp_public_key_file)
    async with app.router.lifespan_context(app):
        yield Served(app, store, key)

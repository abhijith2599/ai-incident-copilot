"""The tool server process. Run with `python -m copilot.mcp_app`.

One MCP server at `/mcp` behind the access checks, plus `/healthz` and `/readyz`, which need no token and
tell nothing but up or down. It starts only with a public key, a valid policy and a reachable audit table.
"""

import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Final

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from copilot.core.config import Settings, get_settings
from copilot.core.db import create_database
from copilot.core.errors import AppError
from copilot.core.logging import configure_logging, get_logger
from copilot.engine.mcp_server.audit import AUDIT_TIMEOUT_SECONDS, PostgresAuditLog
from copilot.engine.mcp_server.auth import JwtVerifier, load_public_key
from copilot.engine.mcp_server.contracts import AuditLog, Policy
from copilot.engine.mcp_server.errors import AuditUnreachableError
from copilot.engine.mcp_server.log_guard import describe, guard_server_logs
from copilot.engine.mcp_server.middleware import AccessMiddleware
from copilot.engine.mcp_server.policy import RolePolicyEngine, SlidingWindowLimiter, load_policy
from copilot.engine.mcp_server.resolver import ScopedProviderResolver
from copilot.engine.mcp_server.tool_call import current_call
from copilot.engine.mcp_server.tools import SERVER_INSTRUCTIONS, register_tools
from copilot.engine.telemetry.live.provider import LiveProvider
from copilot.engine.telemetry.sources.bundle import TelemetrySources
from copilot.request_deadline import RequestDeadlineProtocol

MCP_PATH: Final = "/mcp"
MCP_PORT: Final = 8100
# The compose service name and the published port; any other Host header is refused (DNS rebinding).
ALLOWED_HOSTS: Final = (f"mcp:{MCP_PORT}", f"127.0.0.1:{MCP_PORT}")
MAX_BODY_BYTES: Final = 64 * 1024
MAX_CONNECTIONS: Final = 64
SHUTDOWN_TIMEOUT_S: Final = 10
# Required by the SDK and never contacted: tokens are minted locally and checked with the public key.
ISSUER_URL: Final = "https://incident-copilot.invalid"
log = get_logger(__name__)


@dataclass(frozen=True)
class AuditStore:
    """The audit log together with what its owner has to do with it."""

    log: AuditLog
    check: Callable[[], Awaitable[None]]
    close: Callable[[], Awaitable[None]]


def postgres_store(settings: Settings) -> AuditStore:
    """The audit log of the served process; nothing connects until `check`.

    The access checks admit at most 13 unfinished calls, each writing on one of the pool's 15 connections.
    That holds only while nothing else draws from it, so the readiness probe has a pool of its own.
    """
    writing = create_database(settings, timeout_s=AUDIT_TIMEOUT_SECONDS)
    probing = create_database(settings, timeout_s=AUDIT_TIMEOUT_SECONDS)
    audit = PostgresAuditLog(writing.sessions)

    async def close() -> None:
        await audit.close()  # first: it waits for writes that still need the pool
        await writing.close()
        await probing.close()

    return AuditStore(audit, PostgresAuditLog(probing.sessions).check, close)


def create_mcp_app(
    settings: Settings, store: AuditStore | None = None, *, key: Ed25519PublicKey | None = None
) -> Starlette:
    """Build the ASGI app.

    Args:
        settings: Key, policy, snapshot and database locations.
        store: Where calls are recorded; tests pass an in-memory one. The served process uses Postgres.
        key: Checks the tokens in place of the key file, for a replay in one process.

    Raises:
        KeyFileError: There is no usable public key.
        PolicyFileError: The policy cannot be read or has a mistake.
    """
    guard_server_logs()
    key = key or load_public_key(settings.mcp_public_key_file)
    policy = load_policy(settings.mcp_policy_file)
    store = store or postgres_store(settings)
    client = httpx.AsyncClient(timeout=settings.telemetry_timeout_s)
    live = LiveProvider(TelemetrySources.from_settings(settings, client))
    resolver = ScopedProviderResolver(settings.snapshot_dir, settings.duckdb_memory_limit, live)
    server = _server(key, policy, store.log)
    register_tools(server, current_call, resolver)
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=list(ALLOWED_HOSTS), allowed_origins=[]
        ),
    )
    app.router.routes.extend(_probes(store))
    app.router.redirect_slashes = False
    _manage_resources(app, store, (resolver.close, client.aclose))
    return app


def _server(key: Ed25519PublicKey, policy: Policy, audit: AuditLog) -> MCPServer[None]:
    access = AccessMiddleware(RolePolicyEngine(policy), SlidingWindowLimiter(), audit)
    return MCPServer(
        "incident-copilot",
        instructions=SERVER_INSTRUCTIONS,
        token_verifier=JwtVerifier(key),
        auth=AuthSettings(issuer_url=AnyHttpUrl(ISSUER_URL), resource_server_url=None),
        middleware=[access],
        subscriptions=False,
        log_level=None,  # `core.logging` owns every line
    )


def _probes(store: AuditStore) -> list[Route]:
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def readyz(_request: Request) -> JSONResponse:
        try:
            await store.check()
        except Exception as exc:  # whatever fails, the answer says only that calls would be refused
            log.warning("mcp_not_ready", error=describe(exc))
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    return [Route("/healthz", healthz), Route("/readyz", readyz)]


def _manage_resources(
    app: Starlette, store: AuditStore, closers: tuple[Callable[[], Awaitable[None]], ...]
) -> None:
    """Check the database before serving and close everything after."""
    serve = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(starlette: Starlette) -> AsyncIterator[None]:
        try:
            try:
                await store.check()
            except Exception as exc:
                failure = AuditUnreachableError()
                log.error(
                    "mcp_database_unavailable",
                    code=failure.code,
                    reason=failure.detail,
                    error=describe(exc),
                )
                # `from None`: the server prints this traceback, and driver errors name the database.
                raise failure from None
            async with serve(starlette):
                yield
        finally:
            for close in (*closers, store.close):
                await close()

    app.router.lifespan_context = lifespan


def server_config(app: Starlette, settings: Settings) -> uvicorn.Config:
    """How uvicorn serves the app."""
    return uvicorn.Config(
        app,
        host=settings.mcp_host,
        port=MCP_PORT,
        log_config=None,
        access_log=False,
        server_header=False,
        limit_concurrency=MAX_CONNECTIONS,
        timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_S,
        http=RequestDeadlineProtocol,
        ws="none",  # an upgraded connection would leave the protocol, and with it the deadline
    )


def main() -> int:
    """Serve until stopped; return 1 when the server cannot be set up or started."""
    settings = get_settings()
    configure_logging(settings, "mcp")
    try:
        app = create_mcp_app(settings)
    except AppError as exc:
        log.error("mcp_startup_failed", code=exc.code, error=exc.detail)
        return 1
    server = uvicorn.Server(server_config(app, settings))
    with suppress(KeyboardInterrupt):  # Ctrl+C; uvicorn has shut down properly before it repeats the signal
        server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    sys.exit(main())

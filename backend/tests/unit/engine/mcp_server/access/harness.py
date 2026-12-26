"""A real SDK server behind our access checks, with fake tools and an in-memory audit log."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import anyio
import httpx2
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

from copilot.core.config import get_settings
from copilot.engine.mcp_server.auth import JwtVerifier, mint_token
from copilot.engine.mcp_server.contracts import Caller, CallResult, Policy, Role, ToolCallRecord, ToolName
from copilot.engine.mcp_server.middleware import AccessMiddleware
from copilot.engine.mcp_server.policy import RolePolicyEngine, SlidingWindowLimiter, load_policy
from copilot.engine.mcp_server.tool_call import ToolCall, current_call

KEY = Ed25519PrivateKey.generate()
URL = "http://127.0.0.1:8100/mcp"
MODERN, LEGACY = "2026-07-28", "2025-11-25"
INCIDENT = "inc-20261225T190000Z-313dd0"
WINDOW = {"start": "2026-12-25T19:00:00Z", "end": "2026-12-25T19:30:00Z"}
LOGS = {"service": "gateway", **WINDOW}
DIFF = {"service": "gateway", "commit": "abcdef1"}
Json = dict[str, Any]  # raw JSON of requests and answers


def caller(role: Role = Role.AGENT, *, subject: str = "triage", scope: str = "live") -> Caller:
    return Caller(subject=subject, role=role, scope=scope, jti=uuid4().hex)


def token(role: Role = Role.AGENT, *, subject: str = "triage", scope: str = "live") -> str:
    return mint_token(KEY, caller(role, subject=subject, scope=scope), timedelta(minutes=5))


class MemoryAudit:
    """Keeps records; `before_record` and `before_finish` can fail or hang first."""

    def __init__(self) -> None:
        self.records: list[ToolCallRecord] = []
        self.results: dict[UUID, CallResult] = {}
        self.finished = anyio.Event()
        self.before_record: Callable[[], Awaitable[None]] = anyio.lowlevel.checkpoint
        self.before_finish: Callable[[], Awaitable[None]] = anyio.lowlevel.checkpoint

    async def record(self, call: ToolCallRecord) -> None:
        await self.before_record()
        self.records.append(call)

    async def finish(self, call_id: UUID, result: CallResult) -> None:
        await self.before_finish()
        self.results[call_id] = result
        self.finished.set()

    @property
    def decisions(self) -> list[str]:
        return [record.decision.value for record in self.records]


@dataclass
class Bench:
    """One server and what happened in it."""

    app: Starlette
    audit: MemoryAudit
    ran: list[tuple[ToolCall, Json]] = field(default_factory=list)
    params: list[set[str]] = field(default_factory=list)  # what the tool could read besides its arguments

    async def post(
        self, body: Json | bytes, headers: Mapping[str, str] | None = None, *, bearer: str | None = None
    ) -> httpx2.Response:
        """Send one raw body. `headers` are the MCP headers, by default those of an old client."""
        sent = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
        sent |= headers if headers is not None else {"mcp-protocol-version": LEGACY}
        if bearer != "":
            sent["authorization"] = f"Bearer {bearer or token()}"
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app)) as http:
            return await http.post(URL, content=content, headers=sent)

    async def call(self, name: object, arguments: object, *, bearer: str | None = None, **extra: Any) -> Json:
        """Call a tool as a new-protocol client; return the JSON-RPC answer."""
        body, headers = modern("tools/call", {"name": name, "arguments": arguments, **extra})
        return answer(await self.post(body, headers, bearer=bearer))

    @asynccontextmanager
    async def client(self, bearer: str, *, legacy: bool = False) -> AsyncIterator[Client]:
        """The SDK's own client, connected with `bearer`."""
        transport = httpx2.ASGITransport(app=self.app)
        async with (
            httpx2.AsyncClient(transport=transport, headers={"authorization": f"Bearer {bearer}"}) as http,
            Client(
                streamable_http_client(URL, http_client=http), mode="legacy" if legacy else MODERN
            ) as client,
        ):
            yield client


def modern(method: str, params: Json, **headers: str) -> tuple[Json, dict[str, str]]:
    """A well-formed request of the new protocol; `headers` replace the matching ones."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    sent = {"mcp-protocol-version": MODERN, "mcp-method": method}
    if isinstance(params.get("name"), str):
        sent["mcp-name"] = params["name"]
    sent |= {key.replace("_", "-"): value for key, value in headers.items()}
    return legacy(method, {**params, "_meta": meta}), sent


def legacy(method: str, params: Json) -> Json:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def answer(response: httpx2.Response) -> Json:
    """The JSON-RPC message of a response, sent as JSON or as one server-sent event."""
    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        text = [line for line in text.splitlines() if line.startswith("data: {")][-1].removeprefix("data: ")
    message: Json = json.loads(text)
    return message


ToolBody = Callable[[ToolCall], Awaitable[str]]


async def _echo(call: ToolCall) -> str:
    await anyio.lowlevel.checkpoint()
    return f"data of {call.caller.scope}"


Runner = Callable[..., Awaitable[str]]


def _runner(bench: Bench, body: ToolBody) -> Runner:
    async def run(ctx: Context[Any, Any], **arguments: Any) -> str:
        call = current_call(ctx.request_context)
        bench.params.append(set(ctx.request_context.params or {}))
        bench.ran.append((call, {key: value for key, value in arguments.items() if value is not None}))
        return await body(call)

    return run


def _register(server: MCPServer[Any], run: Runner) -> None:
    @server.tool()
    async def log_errors(  # noqa: PLR0913  # the flat parameters of the real tool
        ctx: Context[Any, Any],
        service: str,
        start: datetime,
        end: datetime,
        contains: str | None = None,
        level: str = "ERROR",
    ) -> str:
        return await run(ctx, service=service, start=start, end=end, contains=contains, level=level)

    @server.tool()
    async def slow_traces(  # noqa: PLR0913  # the flat parameters of the real tool
        ctx: Context[Any, Any],
        service: str,
        start: datetime,
        end: datetime,
        min_duration_ms: int | None = None,
        errors_only: bool = False,
    ) -> str:
        return await run(
            ctx,
            service=service,
            start=start,
            end=end,
            min_duration_ms=min_duration_ms,
            errors_only=errors_only,
        )

    @server.tool()
    async def recent_deploys(
        ctx: Context[Any, Any], start: datetime, end: datetime, service: str | None = None
    ) -> str:
        return await run(ctx, start=start, end=end, service=service)

    @server.tool()
    async def diff(ctx: Context[Any, Any], service: str, commit: str) -> str:
        return await run(ctx, service=service, commit=commit)


def shipped_policy() -> Policy:
    return load_policy(get_settings().mcp_policy_file)


def limited_policy(calls: int) -> Policy:
    """The shipped policy with another number of calls per minute."""
    document = shipped_policy().model_dump(mode="json")
    for role in document["roles"].values():
        role["rate_limit"]["calls"] = calls
    return Policy.model_validate(document)


@asynccontextmanager
async def serve(
    policy: Policy | None = None,
    *,
    body: ToolBody = _echo,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[Bench]:
    """Run the server for one test."""
    audit = MemoryAudit()
    limiter = SlidingWindowLimiter(clock) if clock else SlidingWindowLimiter()
    server = MCPServer(
        "test",
        token_verifier=JwtVerifier(KEY.public_key()),
        auth=AuthSettings(issuer_url=AnyHttpUrl("https://issuer.invalid"), resource_server_url=None),
        middleware=[AccessMiddleware(RolePolicyEngine(policy or shipped_policy()), limiter, audit)],
        subscriptions=False,
        log_level=None,
    )

    @server.prompt()
    def secret_prompt() -> str:
        return "prompt"

    @server.resource("secret://resource")
    def secret_resource() -> str:
        return "resource"

    app = server.streamable_http_app(stateless_http=True)
    bench = Bench(app=app, audit=audit)
    _register(server, _runner(bench, body))
    async with server.session_manager.run():
        yield bench


SHOWN_TO_EXTERNAL = {ToolName.LOG_ERRORS.value, ToolName.SLOW_TRACES.value}

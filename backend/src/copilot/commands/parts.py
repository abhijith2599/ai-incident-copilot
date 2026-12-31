"""Puts the real parts of a run together: tool client, model gateway, recorder and stores."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError

from copilot.commands.messages import CommandMessages, SetupError
from copilot.core.config import Settings
from copilot.core.db import Database, create_database
from copilot.core.logging import get_logger
from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import MAX_RUN_SECONDS, AgentDeps, RunRequest
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.agent.store.models import EvidenceRow, Run
from copilot.engine.agent.tool_client import open_tools
from copilot.engine.incidents.models import RunJobRow
from copilot.engine.llm_gateway.contracts import ChatClient, Route
from copilot.engine.llm_gateway.models import QuotaRow
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from copilot.engine.llm_gateway.registry import Provider, Registry, load_registry
from copilot.engine.llm_gateway.routed import RoutedChat
from copilot.engine.llm_gateway.sender import HttpSender
from copilot.engine.llm_gateway.structured import StructuredChat
from copilot.engine.mcp_server.auth import load_private_key
from copilot.engine.mcp_server.contracts import Role
from copilot.engine.mcp_server.errors import KeyFileError
from copilot.engine.mcp_server.policy import load_policy
from copilot.engine.recorder import PostgresRecordingStore, RecordingChat
from copilot.engine.recorder.models import LlmCall
from copilot.run_token import RunTokenSource

_TABLES: Final[tuple[Any, ...]] = (Run, EvidenceRow, LlmCall, QuotaRow, RunJobRow)  # Any: ORM classes
_DATABASE_SECONDS: Final = 10.0
# The time cap of a run, and a margin for storing its start and its end.
_ABANDONED_AFTER: Final = timedelta(seconds=MAX_RUN_SECONDS, minutes=5)
log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ModelAccess:
    """What a source of model answers may need."""

    registry: Registry
    route: Route
    settings: Settings
    database: Database


type OpenChat = Callable[[ModelAccess], AbstractAsyncContextManager[ChatClient]]


@asynccontextmanager
async def gateway_chat(access: ModelAccess) -> AsyncIterator[ChatClient]:
    """The free-tier models behind the shared limits.

    Raises:
        SetupError: No model of the route has a key, or live calls are switched off.
    """
    if not access.settings.allow_live_llm:
        raise SetupError(CommandMessages.LIVE_OFF)
    sender = HttpSender(_keys(access))
    try:
        yield RoutedChat(access.registry, sender, PostgresQuotaStore(access.database.sessions))
    finally:
        await sender.close()


@asynccontextmanager
async def open_parts(settings: Settings, run: RunRequest, open_chat: OpenChat) -> AsyncIterator[AgentDeps]:
    """Everything one run of a command needs, checked before the run is stored.

    Raises:
        SetupError: Something is missing; its text says what.
    """
    access = _access(settings, run)
    async with checked_database(settings) as database, _parts(settings, access, open_chat, database) as deps:
        yield deps


@asynccontextmanager
async def parts_on(
    database: Database, settings: Settings, run: RunRequest, open_chat: OpenChat
) -> AsyncIterator[AgentDeps]:
    """The same for a process that has its database open, such as the worker.

    Raises:
        SetupError: Something is missing; its text says what.
    """
    async with _parts(settings, _access(settings, run), open_chat, database) as deps:
        yield deps


@asynccontextmanager
async def checked_database(settings: Settings) -> AsyncIterator[Database]:
    """The database, once it is known to answer and to have our tables."""
    database = create_database(settings, timeout_s=_DATABASE_SECONDS)
    try:
        await _check(database, settings)
        yield database
    finally:
        await database.close()


def agent_services(settings: Settings) -> frozenset[str]:
    """The services that the tool server's policy lets the agent ask about."""
    role = load_policy(settings.mcp_policy_file).roles.get(Role.AGENT)
    return frozenset(role.services) if role else frozenset()


@dataclass(frozen=True, slots=True)
class _Access:
    registry: Registry
    route: Route
    tokens: RunTokenSource


def _access(settings: Settings, run: RunRequest) -> _Access:
    registry = load_registry(settings.models_file)
    route = _route(settings, registry, pinned=run.pinned)
    try:
        key = load_private_key(settings.mcp_private_key_file)
    except KeyFileError as error:
        raise SetupError(CommandMessages.NO_SIGNING_KEY.format(reason=error.detail)) from None
    return _Access(registry, route, RunTokenSource(key, run.run_id, run.scope))


@asynccontextmanager
async def _parts(
    settings: Settings, access: _Access, open_chat: OpenChat, database: Database
) -> AsyncIterator[AgentDeps]:
    """Ends the runs that were abandoned, too."""
    async with (
        open_chat(ModelAccess(access.registry, access.route, settings, database)) as chat,
        open_tools(str(settings.mcp_url), access.tokens) as tools,
    ):
        store = PostgresRunStore(database.sessions)
        if closed := await store.close_abandoned(_ABANDONED_AFTER):
            log.info("abandoned_runs_closed", runs=closed)
        recording = RecordingChat(chat, PostgresRecordingStore(database.sessions), access.registry)
        yield AgentDeps(
            llm=StructuredChat(recording),
            tools=tools,
            compress=compress,
            store=store,
            route=access.route,
            services=agent_services(settings),
        )


async def _check(database: Database, settings: Settings) -> None:
    try:
        async with database.sessions() as session:
            for table in _TABLES:
                await session.execute(select(table).limit(0))
    except ProgrammingError:
        raise SetupError(CommandMessages.NO_TABLES) from None
    except Exception:  # the driver has its own errors for a closed port, a wrong password and a timeout
        host = settings.database_url.hosts()[0]
        place = f"{host['host']}:{host['port']}"  # never the whole URL, which holds the password
        raise SetupError(CommandMessages.NO_DATABASE.format(place=place)) from None


def _route(settings: Settings, registry: Registry, *, pinned: bool) -> Route:
    try:
        return registry.route("strong", pinned=pinned)
    except KeyError:
        raise SetupError(CommandMessages.NO_ROUTE.format(file=settings.models_file.name)) from None


def _keys(access: ModelAccess) -> dict[Provider, SecretStr]:
    """The keys of the route's providers only: no other one can be sent anywhere."""
    providers = {access.registry.model(name).provider for name in access.route.models}
    found = {provider: access.settings.api_key(provider.key_env) for provider in providers}
    keys = {provider: key for provider, key in found.items() if key is not None}
    if not keys:
        names = " or ".join(sorted(provider.key_env for provider in providers))
        raise SetupError(CommandMessages.NO_KEY.format(names=names))
    return keys

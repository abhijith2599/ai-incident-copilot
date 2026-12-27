"""How a tool gets its data."""

from typing import Protocol

from copilot.engine.mcp_server.contracts.identity import Caller
from copilot.engine.telemetry.provider import TelemetryProvider


class ProviderUnavailableError(Exception):
    """The caller's data cannot be opened. Carries no reason: the caller only learns that nobody can tell."""


class ProviderResolver(Protocol):
    """Opens the data a caller is bound to."""

    async def resolve(self, caller: Caller) -> TelemetryProvider:
        """The provider for the caller's scope; it depends on nothing the caller typed.

        Raises `ProviderUnavailableError` when that data cannot be opened.
        """
        ...

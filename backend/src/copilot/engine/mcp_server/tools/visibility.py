"""What a caller may see. The policy decides which services; the tools keep every other one out of answers.

This holds for services, addresses, spans, edges, deploys and file names. Free text is shown as written: a log
line, commit message or diff of a visible service can still mention a hidden one, so a role that must not
learn that a service exists must not read the logs of the services that call it.
"""

from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from copilot.engine.mcp_server.tools.text import clean_name
from copilot.engine.telemetry.analysis.graph import is_address_of
from copilot.engine.telemetry.provider import TelemetryProvider


@dataclass(frozen=True, slots=True)
class Visibility:
    """The services a caller may see, and the ones that exist besides them."""

    allowed: AbstractSet[str]
    hidden: AbstractSet[str]

    @classmethod
    def of(cls, provider: TelemetryProvider, allowed: AbstractSet[str]) -> "Visibility":
        """What is visible in the data of `provider`."""
        return cls(allowed, provider.services - allowed)

    def address(self, target: str | None) -> str | None:
        """`target` for display, or None when it belongs to a service the caller may not see."""
        return None if target is None or is_address_of(target, self.hidden) else clean_name(target)

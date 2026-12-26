"""Service names: which ones are databases, and a guard for those that end up in PromQL and LogQL."""

import re
from typing import Final

from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN

APP_SERVICES: Final = ("gateway", "orders", "payments", "inventory")
DATABASE_SERVICES: Final = frozenset({"shoplite-postgres", "shoplite-redis"})
ALL_SERVICES: Final = DATABASE_SERVICES.union(APP_SERVICES)
_SERVICE_NAME_RE = re.compile(SERVICE_NAME_PATTERN)


def require_service_name(service: str) -> str:
    """Return `service` unchanged, or raise `ValueError` if it could change the meaning of a query."""
    # fullmatch, because "$" alone also accepts a trailing newline.
    if not _SERVICE_NAME_RE.fullmatch(service):
        raise ValueError(f"invalid service name {service!r}")
    return service

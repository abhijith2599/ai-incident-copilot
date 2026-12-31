"""Incident ids."""

import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime

INCIDENT_ID_PATTERN = re.compile(r"^inc-\d{8}T\d{6}Z-[0-9a-f]{6}$")
RANDOM_BYTES = 3


def random_suffix() -> str:
    """Return six random hex digits."""
    return secrets.token_hex(RANDOM_BYTES)


def new_incident_id(now: datetime, rand: Callable[[], str] = random_suffix) -> str:
    """Return an id stamped with the UTC hour only.

    It reaches snapshot paths and the agent's context, so a finer stamp would give the injection time away.
    """
    hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return f"inc-{hour:%Y%m%dT%H%M%SZ}-{rand()}"

"""Bounds of what one request reads, and the times of the stream and of a requested run."""

from datetime import timedelta
from typing import Final

INCIDENTS_TAG: Final = "incidents"
DEFAULT_PAGE_SIZE: Final = 20
MAX_PAGE_SIZE: Final = 100
# Forged alerts can join one incident without end, so its detail shows the newest of each.
MAX_ALERTS: Final = 100
MAX_RUNS: Final = 50
MAX_ACTIONS: Final = 50
# A requested run is worthless this long after the request.
REQUEST_EXPIRES_AFTER: Final = timedelta(minutes=10)
EVENT_BATCH: Final = 100
# A client that is gone is noticed at the latest when this cannot be sent.
HEARTBEAT_S: Final = 15.0
HEARTBEAT: Final = ": keep-alive\n\n"

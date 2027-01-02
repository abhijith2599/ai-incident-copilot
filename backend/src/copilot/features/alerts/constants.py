"""What the webhook takes and what follows from it."""

from datetime import timedelta
from typing import Final, NamedTuple

from copilot.engine.agent.contracts import SYMPTOM_ERRORS, SYMPTOM_LATENCY

ALERTS_TAG: Final = "alerts"
GATEWAY: Final = "gateway"


class KnownAlert(NamedTuple):
    """The labels of a rule. They are taken from here and not from the notification."""

    symptom: str
    severity: str


# The rules of infra/prometheus/rules; a test compares them.
KNOWN_ALERTS: Final = {
    "GatewayHighErrorRate": KnownAlert(SYMPTOM_ERRORS, "page"),
    "GatewayHighLatency": KnownAlert(SYMPTOM_LATENCY, "page"),
}

MAX_BODY_BYTES: Final = 64 * 1024
BODY_SECONDS: Final = 10.0
MAX_ALERTS: Final = 50  # Alertmanager is told to send at most 10
MIN_TOKEN_CHARS: Final = 32  # an empty or half-written file is no token

MAX_AGE: Final = timedelta(days=30)  # an older start is no alert of this shop, or no date at all
MAX_AHEAD: Final = timedelta(seconds=30)  # clocks differ a little; more is forged
# The decisive log lines are there 15 s after they were written, and the first minute shows the pattern.
START_AFTER: Final = timedelta(seconds=60)
WORTHLESS_AFTER: Final = timedelta(minutes=10)
# A job with less time than this could run out before a worker takes it, and would keep a real alert that
# joins meanwhile from getting one.
WORTH_QUEUEING: Final = timedelta(minutes=1)

"""Times and limits of the worker."""

from datetime import timedelta
from typing import Final

LEASE: Final = timedelta(seconds=60)
RENEW_EVERY_S: Final = 20.0
RENEW_AGAIN_S: Final = 5.0  # after the database did not answer
MAX_RUNS: Final = 2
POLL_EVERY_S: Final = 2.0
STOP_WITHIN_S: Final = 20.0  # what a cancelled run may take to clean up
FINISH_WITHIN_S: Final = 10.0  # what is left after the report, when the worker has to stop
DATABASE_SECONDS: Final = 10.0

DATA_LAG: Final = timedelta(seconds=15)  # by then all decisive lines of the last moments were stored

# One look can fall into a gap, such as after a restart of Prometheus.
LOOKS_FOR_AN_ALERT: Final = 2
LOOK_AGAIN_S: Final = 15.0
PROMETHEUS_TRIES: Final = 6
PROMETHEUS_AGAIN_S: Final = 5.0

OFFER_SECONDS: Final = 60.0
STORE_AGAIN_S: Final = 3.0

# The shop has recovered after this many healthy looks in a row. Each covers the last minute, so it was fine
# for 105 s, and one good minute between two bad ones is not enough.
LOOK_EVERY_S: Final = 15.0
HEALTHY_LOOKS: Final = 4
LOOK_BACK: Final = timedelta(seconds=60)

STALE_AFTER_S: Final = 60.0  # longer than a round with a database that does not answer

# End codes of a job, besides those of the sweep and of errors.
NOT_CONFIRMED: Final = "not_confirmed"
NO_PROMETHEUS: Final = "prometheus_unavailable"
COOLDOWN: Final = "cooldown"
OVER_CAP: Final = "over_cap"
INCIDENT_CLOSED: Final = "incident_closed"

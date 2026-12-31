"""Names and limits shared by the fault injector."""

from enum import StrEnum
from typing import Final

from shop_control.constants import LEGACY_CONTROL_DIR, Service


class FaultId(StrEnum):
    """Every fault that can be injected. Written to ground truth only."""

    TOXIPROXY_LATENCY = "toxiproxy_latency"
    BAD_REDIS_URL = "bad_redis_url"
    BAD_DEPLOY = "bad_deploy"


class DecoyKind(StrEnum):
    """The harmless events placed around a fault. Written to ground truth only."""

    RESTART = "restart"
    RELEASE = "release"


class Symptom(StrEnum):
    """What the gateway alerts are about; the `symptom` label of infra/prometheus/rules."""

    LATENCY = "latency"
    ERROR_RATE = "error_rate"


# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and stalls for seconds.
SERVICE_URLS: Final = {
    Service.GATEWAY: "http://127.0.0.1:8101",
    Service.ORDERS: "http://127.0.0.1:8102",
    Service.PAYMENTS: "http://127.0.0.1:8103",
    Service.INVENTORY: "http://127.0.0.1:8104",
}
PROMETHEUS_URL: Final = "http://127.0.0.1:9090"
LOKI_URL: Final = "http://127.0.0.1:3100"
ALERTMANAGER_URL: Final = "http://127.0.0.1:9093"

SHOPLITE_SOURCE: Final = "demo/shoplite"
# Below the main checkout, whichever worktree runs the injector. Holds the answers of a run.
STATE_DIR: Final = LEGACY_CONTROL_DIR
OPEN_INCIDENTS_NAME: Final = "open"
BREAKING_CHANGES_NAME: Final = "changes"
RECOVERED_AT_NAME: Final = "recovered_at"
RECORDINGS_NAME: Final = "recordings"
SNAPSHOT_DIR: Final = "backend/snapshots"
GROUND_TRUTH_DIR: Final = "evals/ground_truth"

REDIS_CHECK: Final = "redis"

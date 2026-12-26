"""Names and limits shared by the fault injector."""

from enum import StrEnum
from typing import Final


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


class Service(StrEnum):
    """The ShopLite services."""

    GATEWAY = "gateway"
    ORDERS = "orders"
    PAYMENTS = "payments"
    INVENTORY = "inventory"


# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and stalls for seconds.
TOXIPROXY_URL: Final = "http://127.0.0.1:8474"
SERVICE_URLS: Final = {
    Service.GATEWAY: "http://127.0.0.1:8101",
    Service.ORDERS: "http://127.0.0.1:8102",
    Service.PAYMENTS: "http://127.0.0.1:8103",
    Service.INVENTORY: "http://127.0.0.1:8104",
}
PROMETHEUS_URL: Final = "http://127.0.0.1:9090"
LOKI_URL: Final = "http://127.0.0.1:3100"
ALERTMANAGER_URL: Final = "http://127.0.0.1:9093"

COMPOSE_PROJECT: Final = "copilot"
COMPOSE_FILE: Final = "infra/compose.yaml"
DOCKERFILE: Final = "infra/shoplite.Dockerfile"
SHOPLITE_SOURCE: Final = "demo/shoplite"
# Below the main checkout, whichever worktree runs the injector.
STATE_DIR: Final = "data/shoplite-runtime"
DEPLOY_REPO_DIR: Final = "data/shoplite-deploy-repo"
RUNTIME_ENV_NAME: Final = "demo.env"
LOCK_NAME: Final = "lock"
OPEN_INCIDENTS_NAME: Final = "open"
BREAKING_CHANGES_NAME: Final = "changes"
RECOVERED_AT_NAME: Final = "recovered_at"
RECORDINGS_NAME: Final = "recordings"
SNAPSHOT_DIR: Final = "backend/snapshots"
GROUND_TRUTH_DIR: Final = "evals/ground_truth"

REDIS_URL: Final = "REDIS_URL"
REDIS_CHECK: Final = "redis"

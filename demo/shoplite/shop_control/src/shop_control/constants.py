"""Names of the ShopLite stack."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final


class Service(StrEnum):
    """The ShopLite services."""

    GATEWAY = "gateway"
    ORDERS = "orders"
    PAYMENTS = "payments"
    INVENTORY = "inventory"


# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and stalls for seconds.
TOXIPROXY_URL: Final = "http://127.0.0.1:8474"
# Read by the Toxiproxy server, its command line and our clients alike.
TOKEN_VARIABLE: Final = "TOXIPROXY_AUTH_TOKEN"  # noqa: S105 - the name, not the token
PROXY_SERVICE: Final = "toxiproxy"

COMPOSE_PROJECT: Final = "copilot"
COMPOSE_FILE: Final = "infra/compose.yaml"
DOCKERFILE: Final = "infra/shoplite.Dockerfile"
# All three below the main checkout: there is one stack per machine, whichever worktree acts on it.
CONTROL_DIR: Final = "data/shoplite-control"
# Where the settings file and the lock were before; older checkouts still use it.
LEGACY_CONTROL_DIR: Final = "data/shoplite-runtime"
DEPLOY_REPO_DIR: Final = "data/shoplite-deploy-repo"
RUNTIME_ENV_NAME: Final = "demo.env"
LOCK_NAME: Final = "lock"

REDIS_URL: Final = "REDIS_URL"
# The settings that compose lets the settings file override.
RESTORABLE_SETTINGS: Final[Mapping[Service, frozenset[str]]] = {
    Service.ORDERS: frozenset({REDIS_URL}),
    Service.INVENTORY: frozenset({REDIS_URL}),
}
# The addresses under which the services reach each other through a proxy that can be cleared.
MANAGED_ADDRESSES: Final = frozenset(
    {
        "orders-upstream:18102",
        "inventory-upstream:18104",
        "payments-upstream:18103",
        "inventory-upstream:18204",
        "redis-upstream:16379",
    }
)

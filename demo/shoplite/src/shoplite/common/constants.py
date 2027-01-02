"""Magic values shared by the ShopLite services."""

from decimal import Decimal
from enum import StrEnum


class ServiceName(StrEnum):
    """The four ShopLite services; one image runs exactly one of them."""

    GATEWAY = "gateway"
    ORDERS = "orders"
    PAYMENTS = "payments"
    INVENTORY = "inventory"


APP_HOST = "0.0.0.0"  # noqa: S104 - the service listens inside its own container
APP_PORT = 8000
SERVICE_ENV_VAR = "SHOPLITE_SERVICE"

PROBLEM_JSON = "application/problem+json"
IDEMPOTENCY_HEADER = "Idempotency-Key"
HEALTH_PATHS = frozenset({"/healthz", "/readyz"})

IDEMPOTENCY_TTL_S = 3600
STOCK_CACHE_TTL_S = 30
DEFAULT_HTTP_TIMEOUT_S = 2.0
DB_POOL_MIN = 1
DEFAULT_DB_POOL_MAX = 5
# A request that gets no connection this quickly fails instead of waiting for ever.
POOL_ACQUIRE_TIMEOUT_S = 0.5
# Returning a connection would otherwise inherit the short limit above and fail on a busy machine.
POOL_RELEASE_TIMEOUT_S = 5.0
# A stop has 10 s until Docker kills the process, and the last telemetry has to get out too.
POOL_CLOSE_TIMEOUT_S = 3.0
# A product number comes from the customer; this much of it is enough to find a typing mistake.
MAX_LOGGED_SKU_CHARS = 200

# Prices carry GST, so charged amounts have more than two decimals and rounding matters.
TAX_MULTIPLIER = Decimal("1.18")
MONEY_QUANTUM = Decimal("0.01")

# Large enough that a long load test never drains a SKU.
SEED_QUANTITY = 1_000_000
SEED_PRODUCTS: tuple[tuple[str, str, Decimal], ...] = tuple(
    (f"SKU-{index:03d}", name, Decimal(price))
    for index, (name, price) in enumerate(
        (
            ("Canvas Backpack", "49.99"),
            ("Steel Water Bottle", "19.50"),
            ("Wireless Mouse", "24.90"),
            ("Mechanical Keyboard", "89.00"),
            ("USB-C Hub", "34.25"),
            ("Desk Lamp", "27.75"),
            ("Notebook Set", "9.99"),
            ("Ceramic Mug", "12.40"),
            ("Running Socks", "7.35"),
            ("Yoga Mat", "29.95"),
            ("Phone Stand", "11.15"),
            ("Bluetooth Speaker", "59.90"),
            ("Travel Pillow", "16.80"),
            ("Sunglasses", "39.45"),
            ("Leather Wallet", "44.05"),
            ("Insulated Jacket", "119.00"),
            ("Trail Shoes", "94.60"),
            ("Coffee Beans 1kg", "21.30"),
            ("Herbal Tea Box", "8.65"),
            ("Pocket Umbrella", "14.20"),
        ),
        start=1,
    )
)

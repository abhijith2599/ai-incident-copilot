# ShopLite

Four small FastAPI services (`gateway`, `orders`, `payments`, `inventory`) that the Incident Copilot monitors and
that demo faults are injected into. One package (`shoplite`), one image per service (selected by
`SHOPLITE_SERVICE`). Faults are injected by [`fault_injector/`](fault_injector/README.md).
What it shares with the action executor is in [`shop_control/`](shop_control/README.md).

```powershell
uv sync
uv run pytest -q          # unit tests, no Docker
uv run ruff check .; uv run ruff format --check .; uv run mypy
$env:SHOPLITE_SERVICE = "gateway"; uv run python -m shoplite   # needs ORDERS_URL and INVENTORY_URL
```

Flow: `POST /checkout` (gateway) -> `POST /orders` (orders) -> `POST /payments` (payments) -> `POST /reservations`
(inventory). `GET /products/{sku}` goes gateway -> inventory. Every service has `/healthz` and `/readyz`.
A request waits 0.5 s for a database connection; after that it fails with a 500 and the `TimeoutError` in the log.
Inventory logs `unknown sku <text>` for a product it does not have: at most 200 printable characters of what the
customer typed. Downstream failures surface as `502 application/problem+json`; the gateway never retries.

Logs are one JSON object per line on stdout (`timestamp`, `level`, `message`, `service`, `trace_id`, `span_id`).
Traces and metrics leave through OTLP (`OTEL_*` variables); `OTEL_SDK_DISABLED=true` turns telemetry off.

The orders service needs `SHOPLITE_ORDER_ID_SECRET` (a long random string); order ids are an HMAC of customer and idempotency key.
ShopLite has no authentication by design (it is the demo fault target), so `GET /orders/{id}` has no ownership check.

Run the whole stack with the compose `demo` profile (commands in [docs/setup-windows.md](../../docs/setup-windows.md)):
the four services, their own Postgres and Redis, Toxiproxy between them, and Locust. `uv run pytest -m integration`
tests the running stack. A telemetry collector is optional: without one, each service logs an export failure once
every five minutes and carries on.

Baseline load: `load/locustfile.py` (7 product reads : 3 checkouts), run from the Locust image; results are in
[docs/benchmarks/shoplite-baseline.md](../../docs/benchmarks/shoplite-baseline.md).

Accepted demo behaviour: there is no cross-service compensation. If orders fails after payments charged and inventory reserved, the charge and the reservation stay (the idempotency key is released so the shopper can retry). A payment whose last update finds no free connection stays `pending`, and its retries get a 409.

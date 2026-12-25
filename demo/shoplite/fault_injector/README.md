# Fault injector

Puts the running ShopLite demo into one known failure, records the answer for scoring, and undoes it. It needs the
compose `demo` profile ([docs/setup-windows.md](../../../docs/setup-windows.md)). Run it from this folder:

```powershell
uv run python -m fault_injector inject toxiproxy_latency --variation 1   # incident_id=... started_at=...
uv run python -m fault_injector status
uv run python -m fault_injector clear
```

`inject --json` prints JSON. Exit codes: 0 done, 1 failed (an inject has been rolled back), 2 wrong usage or an
incident is still open or another run is in progress. If the stack was started with an env file, pass the same one before the command:
`python -m fault_injector --env-file ../../../.env inject ...`.

| Fault | Variation 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| `toxiproxy_latency` | payments to inventory, 800 ± 100 ms | orders to payments, 1500 ± 200 ms | payments to inventory, 300 ± 50 ms | inventory to Redis, 400 ± 50 ms |
| `bad_redis_url` | inventory, wrong port | orders, wrong host | inventory, wrong host | orders, database 99 |

## Times
- **`started_at`** is when the fault took effect. For latency, that is the moment Toxiproxy accepted the change, on the
  host clock. For a Redis URL, it is the start of the replacement container (Docker's `State.StartedAt`): the old
  container never had the bad URL and the new one never has a good one. The service is also down for about two seconds
  before that, while Docker swaps the containers.
- **`cleared_at`** is when recovery was confirmed: no altered proxy, every service ready, a product page and a checkout.
- The incident id carries only the UTC hour, because it ends up in snapshot paths. The exact `started_at` is in ground
  truth and on the printed line; the operator passes it to the snapshot exporter as a filter.

## What it writes
- `evals/ground_truth/<incident_id>.json`: the answer. Never mounted into a container, never exported.
- `data/shoplite-runtime/` in the main checkout, shared by every worktree because there is one stack per machine: a
  lock, the open incidents and `demo.env`, the settings that differ from the compose defaults. An empty file means no fault.
  Pass it with `--env-file` if you run `docker compose up` by hand while an incident is open.

## Guarantees
- `inject` refuses to start on an unhealthy or already altered stack, also when another checkout altered it.
- If `inject` fails or is interrupted (Ctrl+C), the fault is undone before the command returns. A killed process cannot
  do that: run `clear`.
- `clear` tries to undo every fault even when one of them fails, and restores the stack before it looks at any record.
  It can be repeated, from any checkout. The incident stays open until recovery is confirmed.
- One `inject` or `clear` runs at a time on a machine.
- The injector leaves no mark on the telemetry. Readiness checks record nothing, so no request appears at the injection
  time. The visits that confirm a recovery look like Locust's, and its container sends them while it runs. Without
  Locust they come from the host, so their spans have a different client address: keep the load running for snapshots.
- Only the affected container is recreated, and only if nothing but the intended setting would change.

## Tests
```powershell
uv run pytest -q                  # no Docker
uv run pytest -m integration -q   # injects and clears both faults on the running stack
```

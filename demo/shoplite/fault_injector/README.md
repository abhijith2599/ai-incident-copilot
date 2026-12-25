# Fault injector

Puts the running ShopLite demo into one known failure, records the answer for scoring, and undoes it. It needs the
compose `demo` profile ([docs/setup-windows.md](../../../docs/setup-windows.md)). Run it from this folder:

```powershell
uv run python -m fault_injector setup                                    # once per machine, and after ShopLite changes
uv run python -m fault_injector inject toxiproxy_latency --variation 1   # incident_id=... started_at=...
uv run python -m fault_injector release orders                           # a harmless deploy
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
| `bad_deploy` | payments, rounding helper | payments, decimal context | orders, total calculation | inventory, stock parsing |

Not every variation is loud enough to page. The alerts need a median above 750 ms, or more than 20 % of one route's
requests failing. Under the baseline load:

| Fault | Pages | Does not page |
|---|---|---|
| `toxiproxy_latency` | 1, 2 | 3, 4 (too little delay) |
| `bad_redis_url` | 1, 2, 3, 4 | |
| `bad_deploy` | 1 (11 of 20 products cannot be bought), 3 (no checkout works), 4 (product pages fail on a cache hit) | 2 (3 of 20 products cannot be bought) |

## The release history
`setup` creates `data/shoplite-deploy-repo/` in the main checkout: a git repository with the ShopLite source, from which
the images are built. Commits on `main` are releases; an annotated tag `deploy/<service>/<time>` marks each deploy. The
copilot reads it as evidence, so it holds only the files in the allow-list of `deploy_repo.py`, an invented author, and no
word about faults. The same ShopLite source gives the same baseline commit on every machine.

- `bad_deploy` commits a change with an ordinary message and deploys it. Variation 2 ships a harmless release of another
  service first, 3 and 4 ship one afterwards, so the latest deploy is not always the culprit.
- `release <service>` ships a harmless change by hand. Use it around the other faults too, or a deploy in a snapshot
  would always mean `bad_deploy`.
- `clear` deploys the previous release again, which adds a deploy tag as a real rollback does, and reverts the commit.
  Export the snapshot before `clear`, or the rollback in it gives the answer away.
- Each release builds an image tagged with its commit. Delete old ones with `docker image rm`.

## Times
- **`started_at`** is when the fault took effect. For latency, that is the moment Toxiproxy accepted the change, on the
  host clock. For a Redis URL or a deploy, it is the start of the replacement container (Docker's `State.StartedAt`):
  the old container never had the bad setting and the new one never has a good one. The service is also down for about two seconds
  before that, while Docker swaps the containers.
- **`cleared_at`** is when recovery was confirmed: no altered proxy, every service ready, a product page and a checkout.
- The incident id carries only the UTC hour, because it ends up in snapshot paths. The exact `started_at` is in ground
  truth and on the printed line; the operator passes it to the snapshot exporter as a filter.

## What it writes
- `evals/ground_truth/<incident_id>.json`: the answer. Never mounted into a container, never exported.
- `data/shoplite-runtime/` in the main checkout, shared by every worktree because there is one stack per machine: a
  lock, the open incidents and `demo.env`, the settings that differ from the compose defaults. That file also names the
  deployed images, so pass it with `--env-file` whenever you run `docker compose up` by hand. If you forgot, `setup`
  puts the deployed releases back.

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
uv run pytest -m integration -q   # injects and clears all three faults on the running stack
```

# Fault injector

Puts the running ShopLite demo into one known failure, records the answer for scoring, and undoes it. It needs the
compose `demo` profile ([docs/setup-windows.md](../../../docs/setup-windows.md)). Run it from this folder:

```powershell
uv run python -m fault_injector setup                                    # once per machine, and after ShopLite changes
uv run python -m fault_injector inject toxiproxy_latency --variation 1   # incident_id=... started_at=...
uv run python -m fault_injector release orders                           # a harmless deploy
uv run python -m fault_injector restart payments                         # a harmless restart
uv run python -m fault_injector record bad_deploy:1:42                   # fault:variation:seed, unattended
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

- `bad_deploy` commits a change and deploys it. Which commits break something is known only in the private state
  (`data/shoplite-runtime/changes/`).
- `release <service>` ships a harmless change: a reworded docstring, a constant or a small refactoring, often in the same
  file that a bad deploy changes.
- Every commit takes its message at random from one pool, breaking and clean-up commits included, so a message says
  nothing.
- `clear` ships a new release without the breaking change. Every service whose release contained the change is deployed
  again, or its next diff would show an earlier fault. Export the snapshot before `clear`.
- Each release builds an image tagged with its commit. Delete old ones with `docker image rm`.

## Recording snapshots
`record` takes any number of cases and runs unattended. It holds a keep-awake request, so the laptop does not sleep.

1. It checks that the checkout is clean, 5 GB of disk are free and no incident is open. A variation that does not page is
   refused.
2. It waits for 20 quiet minutes: steady traffic, no alert, no start of a service, no recovery, and a checkout p95 of at
   most 144 ms, twice that of an idle laptop.
3. It runs the harmless events and the fault, waits for the alert, exports 15 minutes before to 5 after it, and clears.
   The wrong alert or a busy host ends the attempt: more than 50 % CPU on average, 75 % over any 90 s, or 60 % from the
   fault to the alert. The answer file keeps the load and the p95.
4. It checks the snapshot (`backend/scripts/check_recording.py`): all sources complete, no pause in the traffic above 60 s,
   the expected alert, every harmless event inside the window and nothing else, no trace of another fault.

An attempt that fails in any way is cleared, deleted and repeated (`--attempts`, default 2). `--public` marks recordings
whose answers anybody can read, so that they never count in scores.

**Harmless events.** Every snapshot shows two releases and two restarts without a release, whatever the fault is. A bad
deploy is one of the two releases, a bad Redis URL one of the two restarts, and slowness starts together with a harmless
one. The four events are 20 to 25 s apart and the fault is equally often the first, second, third or last. The seed
decides the order, the gaps and the services; the answer file lists the events and the seed.

`tests/unit/recording/test_guessing.py` plays simple rules against 1,500 seeds per fault. Rules about order, spacing, kinds
and services name the guilty event in 24-28 % of the cases, and chance is 25 %. Rules that also know how long the alert
usually takes (86-127 s) reach 36-67 %: that is real evidence, and it is no use against slowness, where it always names a
harmless event.

A guesser that is trained on labelled cases combines such rules and does better than each of them. **Every published
evaluation (P6) must report a learned pattern guesser as a baseline** next to the agent: only the part above it shows that
the agent reads the evidence.

**Limits.** The gateway is never at fault, only next to it. After a bad deploy, the broken service gets no harmless
release: it would contain the defect too.

**Interrupting.** Ctrl+C undoes the fault and deletes the unfinished recording. After a crash, the next `record` does the
same. Repeat the same command to go on: finished cases are skipped (`data/shoplite-runtime/recordings/`).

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
- `data/shoplite-runtime/` in the main checkout, shared by every worktree because there is one stack per machine: the
  open incidents, the breaking commits and the progress of recordings. It holds answers, so only the injector reads it.
- `data/shoplite-control/` beside it, shared with the action executor ([shop control](../shop_control/README.md)): the
  lock and `demo.env`, the settings that differ from the compose defaults, with the token of the Toxiproxy API. That
  file also names the deployed images, so pass it with `--env-file` whenever you run `docker compose up` by hand. If
  you forgot, `setup` puts the deployed releases back.

## Guarantees
- `inject` refuses to start on an unhealthy or already altered stack, also when another checkout altered it.
- If `inject` fails or is interrupted (Ctrl+C), the fault is undone before the command returns. A killed process cannot
  do that: run `clear`.
- `clear` tries to undo every fault even when one of them fails, and restores the stack before it looks at any record.
  It can be repeated, from any checkout. The incident stays open until recovery is confirmed.
- One command that changes something runs at a time on a machine; a `record` counts as one until its last case ends.
- The injector leaves no mark on the telemetry. Readiness checks record nothing, so no request appears at the injection
  time. The visits that confirm a recovery look like Locust's, and its container sends them while it runs. Without
  Locust they come from the host, so their spans have a different client address: keep the load running for snapshots.
- Only the affected container is recreated, and only if nothing but the intended setting would change.

## Tests
```powershell
uv run pytest -q                  # no Docker
uv run pytest -m integration -q   # injects and clears all three faults on the running stack
```

# ShopLite baseline (no fault)

Two 10-minute Locust runs through the gateway: 5 users, 1-3 s wait, 7 product reads for every 3 checkouts.

- **Date and laptop:** 2026-12-25, 16 GB laptop (Intel i3-1215U, 8 logical CPUs, Docker VM 7.6 GB).
- **The laptop was not idle.** The copilot `core` services and an unrelated OpenTelemetry Collector test stack
  (4-6 containers) ran on the same Docker VM. Treat latency and errors as a loaded-machine result, not as what ShopLite
  can do. **A clean baseline on an idle machine is pending.**
- No telemetry collector was running, so every OTLP export failed and was retried in the background.

## Load, from Locust

| Run (UTC) | Route | Requests | Req/s | p50 (ms) | p95 (ms) | Errors |
|---|---|---|---|---|---|---|
| 1 (16:35-16:45) | `GET /products/{sku}` | 897 | 1.49 | 95 | 1000 | 0.33 % |
| 1 | `POST /checkout` | 363 | 0.60 | 440 | 2500 | 5.79 % |
| 1 | all | 1260 | 2.10 | 140 | 1500 | 1.90 % |
| 2 (16:47-16:57) | `GET /products/{sku}` | 917 | 1.52 | 69 | 830 | 0 % |
| 2 | `POST /checkout` | 409 | 0.68 | 260 | 2100 | 3.42 % |
| 2 | all | 1326 | 2.20 | 100 | 1300 | 1.06 % |

## Where the errors come from

All 38 errors (24 and 14) were 502s. Locust reports only the status, so the cause was checked in the gateway's logs for
both runs: every 502 has a matching `upstream_failed` line with `ReadTimeout`, the 2 s upstream timeout. Those logs are
not in the repo. In run 1 the median duration rose in all four services at the same time, so run 2 sampled host CPU
every 10 s (mean 80 %, range 29-100 %). Grouping gateway requests by the nearest sample:

| Host CPU | Checkouts | Checkout p50 / p95 (ms) | Product reads | Product p50 / p95 (ms) | 502s |
|---|---|---|---|---|---|
| under 50 % | 69 | 49 / 122 | 130 | 8 / 26 | 0 |
| 50-80 % | 121 | 170 / 911 | 285 | 28 / 218 | 0 |
| 80 % and over | 219 | 413 / 2293 | 502 | 114 / 840 | 14 |

These are the gateway's own request durations. All 14 errors fall in the busiest group, which points to CPU contention on
the host. Alert thresholds should be set from an idle-machine run, or a busy laptop will look like an incident.

## Memory

Highest `docker stats` value over both runs (87 samples), and the compose `mem_limit`. Limits at least twice the peak
were lowered after the runs, except Redis, whose 32 MB `maxmemory` needs headroom. No container was OOM-killed.
**The lowered limits have not been load-tested yet**; only the integration tests have run under them, without Locust.

| Container | Peak (MiB) | Limit during the runs | Limit now |
|---|---|---|---|
| gateway | 84 | 128m | 128m |
| orders | 84 | 128m | 128m |
| payments | 84 | 128m | 128m |
| inventory | 88 | 128m | 128m |
| shoplite-postgres | 34 | 256m | 128m |
| shoplite-redis | 12 | 64m | 64m |
| toxiproxy | 13 | 64m | 32m |
| locust | 44 | 160m | 96m |

Highest total in one sample: 416 MiB. The Postgres limit stays above twice its peak because connection faults will open
many more connections than this load does.

## Repeat it

```powershell
docker compose -f infra/compose.yaml --profile demo up -d --build --wait
# after 10 minutes, stop Locust to print its final table
docker compose -f infra/compose.yaml --profile demo stop locust
docker compose -f infra/compose.yaml --profile demo logs --no-log-prefix locust --tail 30
```

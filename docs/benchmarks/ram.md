# RAM baselines

One row per measurement, appended by `scripts/measure_ram.ps1`. Add the host-side RAM in use (Task Manager) in the
Notes column by hand. Memory is MiB per container from `docker stats --no-stream`.

| Date | Profile | Label | Containers (MiB) | Total (MiB) | Notes |
|------|---------|-------|------------------|-------------|-------|
| 2026-12-25 | core | 16gb | copilot-redis-1 4, copilot-api-1 78, copilot-postgres-1 168 | 250 | host at 13.9 of 15.7 GB with other apps open |
| 2026-12-26 | demo+observability | 16gb | copilot-otel-collector-1 100, copilot-prometheus-1 56, copilot-loki-1 102, copilot-jaeger-1 54, copilot-alertmanager-1 12, copilot-locust-1 42, copilot-toxiproxy-1 8, copilot-inventory-1 66, copilot-gateway-1 68, copilot-payments-1 68, copilot-orders-1 71, copilot-shoplite-postgres-1 35, copilot-shoplite-redis-1 4, copilot-api-1 89, copilot-redis-1 10, copilot-postgres-1 167 | 951 | end of the clean 10-minute run; host at 13.3 of 15.7 GB |

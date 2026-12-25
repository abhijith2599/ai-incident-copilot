# RAM baselines

One row per measurement, appended by `scripts/measure_ram.ps1`. Add the host-side RAM in use (Task Manager) in the
Notes column by hand. Memory is MiB per container from `docker stats --no-stream`.

| Date | Profile | Label | Containers (MiB) | Total (MiB) | Notes |
|------|---------|-------|------------------|-------------|-------|
| 2026-12-25 | core | 16gb | copilot-redis-1 4, copilot-api-1 78, copilot-postgres-1 168 | 250 | host at 13.9 of 15.7 GB with other apps open |

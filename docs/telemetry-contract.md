# Telemetry contract

What ShopLite's telemetry looks like in the backends, checked against the running stack on 2026-12-25 (collector
0.167.0, Prometheus 3.17.0, Loki 3.7.11, Jaeger 2.23.0). The pipeline is `infra/otel/collector.yaml`.

Six services are visible: `gateway`, `orders`, `payments`, `inventory`, `shoplite-postgres`, `shoplite-redis`. The
fault proxy must appear nowhere; `backend/tests/integration/telemetry/test_leakage_live.py` checks the backends.

## Prometheus (`:9090`)
Every series has `service_name`, and `job` with the same value.

| Metric | Services | Other labels |
|---|---|---|
| `http_server_request_duration_seconds_{bucket,count,sum}` | the 4 app services | `http_route`, `http_request_method`, `http_response_status_code`, `instance` (new for each container start) |
| `http_client_request_duration_seconds_{bucket,count,sum}` | app services that call others | `server_address` (`orders-upstream`, `payments-upstream`, `inventory-upstream`) |
| `container_cpu_usage_nanoseconds_total`, `container_memory_usage_total_bytes`, `container_restarts_total` | all 6 | `container_name` |
| `postgresql_backends`, `postgresql_connection_max`, `postgresql_commits_total`, `postgresql_rollbacks_total` | `shoplite-postgres` | `postgresql_database_name` on per-database metrics |

Do not use `container_cpu_utilization_ratio`: it averages since the Docker VM started (ADR 0003).

The metric tools use the queries in `backend/config/telemetry/metrics.yaml`; each returned one series per service:

| Metric | Unit | Range seen without a fault, about 2.3 requests/s |
|---|---|---|
| `error_rate` | share, 0 to 1 | 0 |
| `latency_p95` | seconds | gateway 0.06-1.20 |
| `saturation` | CPU cores | gateway 0.01-0.30 |
| `db_connections` | connections, the collector's own included | 3-7 |
| `container_restarts` | count | 0 |

## Loki (`:3100`)
- The only index label is `service_name`. The line is the app's `message`, or the raw line for Postgres and Redis.
- Structured metadata: `trace_id`, `span_id`, `severity_text`, `container_id`, `stream`, and the app's own fields
  (`method`, `path`, `status`, `duration_ms`). Filter with `| trace_id="..."`.
- Postgres and Redis lines have no `trace_id` or `severity_text`.
- After a restart, lines that Loki replays from its write-ahead log are invisible to queries for windows older than
  3 hours until they are flushed (30 minutes without new lines, or `POST /flush`).

## Jaeger (`:16686`, v3 API)
- `GET /api/v3/traces` with `query.serviceName`, `query.startTimeMin`, `query.startTimeMax` (RFC 3339) and
  `query.searchDepth` (at most 10,000 and at most `max_traces`). No match is a 404 with `No traces found`.
- `query.serviceName` is optional. `query.durationMin` (`250ms`) and `query.attributes` (`{"error":"true"}`) are
  compared with the same span as the time range. A trace whose failing span starts after the range is not found, so
  `LiveProvider` searches one minute past the end of a window.
- Jaeger keeps its newest `max_traces` traces in memory and does not report which time that covers.
- The answer is OTLP JSON with hex ids. `infra/jaeger/sample-v3-traces.json` is a recording cut down to two traces.
- Each app service writes a few root spans of its own (`CREATE`, `SELECT`) when it starts.
- `client.address` on internal calls is one fixed container address, that of the proxy hop, for every service.

## Alertmanager (`:9093`)
`GET /api/v2/alerts?active=true` returns `GatewayHighErrorRate` (`symptom="error_rate"`) and `GatewayHighLatency`
(`symptom="latency"`), always with `service="gateway"` and `severity="page"`. It forgets
an alert once it is resolved; `LiveProvider` reads those from the `ALERTS` series of Prometheus, whose times are up to
15 s late.

## What counts as recorded
- `PROM_RETENTION` and `LOKI_RETENTION` in `.env` tell the copilot how far back the two remember. They must equal the
  values the stack was started with.
- A window begins where its recording does: at the first sample of `up{job="otel-collector"}` for metrics, alerts and
  spans, at the first line of any service for logs. Without either the answer is `outside_coverage`.
- When those samples are missing for more than a minute later on, or Prometheus can't tell, the answer is `truncated`.
  Lines that got lost while the collector was up, because Loki was down, go unnoticed.
- Loki filters by the raw text, and secrets are sorted out afterwards. So that nothing shows whether a guess hit a
  masked secret, every text search is `truncated` when the service wrote more than 5,000 lines in the window.

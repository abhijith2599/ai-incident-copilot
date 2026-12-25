# AI Incident Copilot

[![CI](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml)

An open, measurable reference implementation of an AI SRE agent. It triages production incidents: it gathers
metrics, logs and traces through MCP tools, diagnoses the likely root cause with cited evidence, and proposes a
remediation that a human approves before it runs. The focus is doing this safely and measurably: server-side tool
authorization, injection-resistance measured on agent behaviour, deterministic snapshot replay, and a CI eval gate.

Status: under construction (phase P0, foundations).

## Setup
See the [Windows setup guide](docs/setup-windows.md).

## Snapshot format
A snapshot is the telemetry around one incident, frozen on disk so that runs and evals can be repeated:
```
backend/snapshots/<incident_id>/
  manifest.json    window, services, state of each source, row count and sha256 of each file
  metrics.parquet  ts, service, metric, value, labels
  logs.parquet     ts, service, level, message, trace_id, attributes
  spans.parquet    trace_id, span_id, parent_span_id, service, operation, start, duration_ms, error, attributes
  alerts.json      alerts that started in the window
  deploys.json     deploy markers, each with its diff (none for a first deploy)
```
Export one from the running stack, from `backend/`, **while the alert is still firing** (Alertmanager drops
resolved alerts):
```
uv run python scripts/export_snapshot.py --incident-id <id> --started-at <UTC time ending in Z>
```
- All times are UTC. The window is 30 minutes either side of the start; when its end is clipped to the time of the
  export, the manifest says `window_truncated: true`.
- A source is all or nothing. If one of its queries fails (one metric of one service, say), the manifest marks the
  whole source `unavailable`, its file is absent and the log names the failed queries. The export still succeeds.
- Exit code 1 means nothing was written: every source failed, the snapshot exists or it would leak the answer.
- Truncated results (20,000 log lines per service, 4,999 traces per service and 10 minutes, 64 KiB per diff) and
  queries that returned nothing are logged as warnings, not recorded in the manifest.

## Numbers
No numbers yet: every number here will come from a run with a manifest.

## Decisions
Architecture decisions are in [docs/adr](docs/adr).

Licensed under the [Apache License 2.0](LICENSE).

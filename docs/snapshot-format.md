# Snapshot format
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
uv run python scripts/export_snapshot.py --incident-id <id> --since <injector's started_at> --wait-after-alert 300 --require-all
```
- **Start:** the snapshot is centred on the start of the first gateway alert, never on the time the fault was
  injected, which would give the answer's timing away. For the same reason the id carries only the UTC hour.
- `--since` only skips alerts of an earlier run and is stored nowhere (default: the hour in the id). `--started-at`
  is for incidents without a gateway alert: pass the time of the first visible symptom, never the injector's. It
  is refused (exit code 2) while a gateway alert is firing.
- `--wait-after-alert` reads the other sources no earlier than that many seconds after the start. The export warns
  when the window holds less than two minutes after the start.
- On the 8 GB laptop (`infra/lean-live.env`) Jaeger keeps 5,000 traces, about 38 minutes at the baseline load. The
  export must finish within about 7 minutes of the alert, or the oldest traces of the window are gone; 300 seconds of
  waiting fit.
- All times are UTC. The window is 30 minutes either side of the start; when its end is clipped to the time of the
  export, the manifest says `window_truncated: true`.
- A source is all or nothing. If one of its queries fails twice, or metrics, logs or spans return no row at all, the
  manifest marks the whole source `unavailable`, its file is absent and the log says why. The export still succeeds
  unless `--require-all` is given.
- Exit code 1 means nothing was written: no start was found, metrics, logs, spans and alerts are all unavailable,
  the snapshot exists, it would leak the answer or the disk refused it.
- Logs and traces are read in 10-minute slices of at most 20,000 lines and 4,999 traces per service. An overfull
  slice keeps its newest lines. Diffs are cut at 64 KiB. Cuts and services without rows are logged as warnings.

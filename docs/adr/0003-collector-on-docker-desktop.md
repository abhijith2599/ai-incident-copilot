# 0003. Collect logs and container metrics with one OTel Collector on Docker Desktop

## Context
ShopLite logs must reach Loki with a service name and trace ids, and container metrics must reach Prometheus. The
open question was whether a collector container can do both on Docker Desktop for Windows. A spike tested it on the
16 GB laptop: Docker Desktop 4.98.0 (engine 29.9.2, WSL2, containerd image store on, default log driver `local`) and
`otel/opentelemetry-collector-contrib:0.167.0`. The 8 GB laptop has not been tested.

## Decision
- **Logs:** the `file_log` receiver on `/var/lib/docker/containers`. No sidecar or second agent is needed.
- **Container metrics:** the `docker_stats` receiver on the Docker socket. No cAdvisor.
- **The collector runs as `user: "0:0"` with `cap_drop: [ALL]`.** The image default (10001:10001) cannot do either job.

## Evidence
| Test | Result |
|---|---|
| Default user | Collector exits: `permission denied` on the socket (0:0, mode 660). A root-owned named volume also fails |
| Default user plus `group_add: ["0"]` | Metrics work. **No logs and no warning:** the log directory is 0710, so it cannot be listed |
| Root without capabilities | Logs, metrics and the state volume all work |
| Container on the `local` driver | Writes no `*-json.log`, so each service must set `json-file` itself |
| Service name | `labels: com.docker.compose.service` arrives in each line's `attrs`; an unlabelled container was dropped |
| App JSON | Body, severity and trace id correct; found in Loki by `trace_id`. Banners and broken JSON stay as raw lines |
| 60 KB line, split by Docker into 16 KB chunks | Rejoined, with stderr lines in between |
| Container recreated by compose 9 times | All 9 shutdown lines and all new containers' lines arrived |
| Recreated while the collector was stopped | New container read from its first line. The old one's last line was lost with its file |
| Rotation, 1,900 lines/s (1 MB files) and 8,000 lines/s (10 MB files) | 40,000 of 40,000 and 200,000 of 200,000, no duplicates |
| Rotation while the collector was stopped | `*-json.log` lost 4,472 of 6,000 lines; `*-json.log*` lost none |
| Flat out, 79,000 lines/s | Lost 59% with `*-json.log`, 18% with `*-json.log*`. The first loss logged no warning |
| Loki stopped for 30 s at about 160 lines/s | 18,000 of 18,000 in Loki, no duplicates |
| `docker_stats` | Memory, CPU and restart series arrived with `service_name`; the running Toxiproxy was absent |

## Consequences
- Root in the container adds little risk beyond the socket, which already gives control of Docker (`:ro` does not limit
  API calls). This is acceptable for a local demo, not for production.
- **Do not use `container_cpu_utilization_ratio`.** It read 0.24 for a container at 84% CPU: it is the average since the
  VM booted, in percent. Use `rate(container_cpu_usage_nanoseconds_total[1m]) / 1e9` (CPU cores), which read 0.70.
- `retry_on_failure` makes the receiver wait when the pipeline is full instead of dropping lines. Delivery becomes
  at-least-once: an overload run produced 800 duplicates.
- Loki with its default config was OOM-killed at 250 MB, twice, under the flat-out load. At 300 MB it survived the
  outage test (103 MB used). The 200 MB lean cap needs its own check.
- `docker_stats` logs a harmless `Could not inspect updated container` error when a container disappears.
- Revisit if Docker Desktop hides the log directory. The next option is a sidecar that reads logs from the socket.

## Status
Accepted

## Date
2026-12-25

## Appendix: configuration to reuse
Compose, for each service whose logs we want, and for the collector:

```yaml
logging:
  driver: json-file
  options: {max-size: 10m, max-file: "3", labels: com.docker.compose.service}
```
```yaml
user: "0:0"
cap_drop: [ALL]
security_opt: ["no-new-privileges:true"]
volumes:
  - /var/lib/docker/containers:/var/lib/docker/containers:ro
  - /var/run/docker.sock:/var/run/docker.sock:ro
  - otelcol-data:/var/lib/otelcol
```

Collector. In 0.167.0 `filelog`, `otlphttp`, `container_labels_to_metric_labels` and the `batch` processor are
deprecated; these are the current names, with batching in the exporter. This exact file passed `validate` and delivered
logs to Loki 3.7.11 and metrics to Prometheus 3.17.0 (OTLP receiver, `service.name` and `container.name` promoted).

```yaml
extensions:
  file_storage: {directory: /var/lib/otelcol, create_directory: true}  # lets `validate` run without the volume
receivers:
  file_log:
    include: ["/var/lib/docker/containers/*/*-json.log*"]  # trailing * = rotated files too
    start_at: end
    include_file_path: true
    include_file_name: false
    storage: file_storage
    retry_on_failure: {enabled: true}
    operators:
      - type: json_parser
        parse_to: attributes
        timestamp:
          parse_from: attributes.time
          layout_type: gotime
          layout: "2006-01-02T15:04:05.999999999Z07:00"
      - type: filter  # drops containers that did not opt in
        expr: 'attributes.attrs == nil or attributes.attrs["com.docker.compose.service"] == nil'
      - type: regex_parser
        parse_from: attributes["log.file.path"]
        regex: '/containers/(?P<container_id>[0-9a-f]{64})/'
      - type: add
        field: attributes.chunk_key
        value: EXPR(attributes.container_id + attributes.stream)
      - type: recombine  # Docker splits lines longer than 16 KB
        combine_field: attributes.log
        combine_with: ""
        is_last_entry: attributes.log endsWith "\n"
        source_identifier: attributes.chunk_key
        force_flush_period: 5s
      - {type: move, from: attributes.container_id, to: 'resource["container.id"]'}
      - {type: move, from: 'attributes.attrs["com.docker.compose.service"]', to: 'resource["service.name"]'}
      - {type: add, field: body, value: 'EXPR(trimSuffix(attributes.log, "\n"))'}
      - {type: retain, fields: [attributes.stream]}
      - type: json_parser
        if: 'resource["service.name"] in ["gateway", "orders", "payments", "inventory"] and body startsWith "{"'
        parse_to: attributes
        on_error: send_quiet
        severity: {parse_from: attributes.level, mapping: {fatal: critical}}
        trace:
          trace_id: {parse_from: attributes.trace_id}
          span_id: {parse_from: attributes.span_id}
      - {type: move, if: 'attributes.message != nil', from: attributes.message, to: body}
  docker_stats:
    collection_interval: 15s
    excluded_images: ["*toxiproxy*"]
    container_labels_to_resource_attributes: [{strict: com.docker.compose.service}]
    metrics: {container.restarts: {enabled: true}}
processors:
  memory_limiter: {check_interval: 1s, limit_mib: 160, spike_limit_mib: 40}
  transform/drop_duplicates:  # already on the record as trace context, severity, resource and time
    log_statements:
      - delete_matching_keys(log.attributes, "^(trace_id|span_id|level|service|timestamp)$")
  transform/compose_service:
    metric_statements:
      - set(resource.attributes["service.name"], resource.attributes["container.label.com.docker.compose.service"])
      - delete_key(resource.attributes, "container.label.com.docker.compose.service")
  filter/telemetry_visible:
    error_mode: ignore
    metric_conditions:
      - >-
        resource.attributes["service.name"] == nil or not IsMatch(resource.attributes["service.name"],
        "^(gateway|orders|payments|inventory|shoplite-postgres|shoplite-redis)$")
exporters:
  otlp_http/loki: {endpoint: "http://loki:3100/otlp", sending_queue: {batch: {flush_timeout: 2s}}}
  otlp_http/prometheus: {endpoint: "http://prometheus:9090/api/v1/otlp", sending_queue: {batch: {flush_timeout: 2s}}}
service:
  extensions: [file_storage]
  pipelines:
    logs:
      receivers: [file_log]
      processors: [memory_limiter, transform/drop_duplicates]
      exporters: [otlp_http/loki]
    metrics/docker:
      receivers: [docker_stats]
      processors: [memory_limiter, transform/compose_service, filter/telemetry_visible]
      exporters: [otlp_http/prometheus]
```

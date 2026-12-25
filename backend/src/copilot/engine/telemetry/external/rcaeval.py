"""Convert one RCAEval RE3-OB case into snapshot tables. No network, no labels.

Column layout recorded on 2026-12-25 from `re3ob_cartservice_f1_1`:

* `metrics.parquet`, 1441 rows, 1 Hz: `time` BIGINT (epoch s), then 69 DOUBLE columns named
  `<service>_<metric>`, for example `cartservice_latency-90`. Some hold nulls or NaN.
* `logs.parquet`, 65025 rows: `timestamp` BIGINT (epoch s), `container_name`, `message`. No level.
* `traces.parquet`, 148799 rows: `time` (mm:ss text), `traceID`, `spanID`, `serviceName`, `methodName`,
  `operationName`, `parentSpanID` (null on roots), `startTimeMillis`, `startTime` (epoch us),
  `duration` (us), `statusCode` (gRPC or HTTP code, null when absent).
* `inject_time.txt`: epoch seconds as text. The converter never opens it.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS, MAX_WINDOW
from copilot.engine.telemetry.models import IncidentId, TimeWindow
from copilot.engine.telemetry.snapshot.format import METRICS_SCHEMA, SnapshotHeader, SnapshotTables
from copilot.engine.telemetry.snapshot.provider import DEFAULT_MEMORY_LIMIT

TIME_COLUMN: Final = "time"
_LABEL_KEY: Final = "rcaeval_metric"
# Fractions of the case duration cut from the two ends. The ranges never overlap, so the window's
# midpoint always moves off the dataset's midpoint.
_LARGE_TRIM: Final = (0.12, 0.20)
_SMALL_TRIM: Final = (0.02, 0.08)
_BYTE_MAX: Final = 255

# The dataset has no log level, so it is read from the message text.
_LOGS_SQL: Final = r"""
SELECT to_timestamp("timestamp") AS ts, container_name AS service,
       CASE WHEN regexp_matches(message, '(?i)(^(fail|crit):|\berror\b|exception)') THEN 'ERROR'
            WHEN regexp_matches(message, '(?i)^warn') THEN 'WARN'
            ELSE 'INFO' END AS level,
       left(message, ?) AS message, NULL::VARCHAR AS trace_id, '{}' AS attributes
FROM read_parquet(?)
WHERE to_timestamp("timestamp") >= ? AND to_timestamp("timestamp") < ?
ORDER BY ts
"""

# A non-zero status is an error for gRPC codes and for the HTTP 4xx values the services record.
_SPANS_SQL: Final = """
SELECT traceID AS trace_id, spanID AS span_id, parentSpanID AS parent_span_id, serviceName AS service,
       operationName AS operation, make_timestamptz(startTime) AS start, duration / 1000.0 AS duration_ms,
       coalesce(statusCode <> 0, false) AS error,
       CASE WHEN statusCode IS NULL THEN '{}'
            ELSE json_object('status_code', statusCode)::VARCHAR END AS attributes
FROM read_parquet(?)
WHERE make_timestamptz(startTime) >= ? AND make_timestamptz(startTime) < ?
ORDER BY start
"""


def convert_case(
    case_dir: Path, incident_id: IncidentId, memory_limit: str = DEFAULT_MEMORY_LIMIT
) -> tuple[SnapshotHeader, SnapshotTables]:
    """Build the snapshot header and tables of one downloaded case.

    Alerts and deploys do not exist in the dataset, so they stay unavailable. `started_at` is the window
    start, a placeholder until a symptom alert is derived from the metrics.
    """
    wide = pq.read_table(case_dir / "metrics.parquet")
    window = _window(wide, incident_id)
    logs, spans = _read_events(case_dir, window, memory_limit)
    metrics = _metrics_long(wide, window)
    header = SnapshotHeader(
        incident_id=incident_id,
        started_at=window.start,
        window=window,
        window_truncated=True,
        origin="rcaeval",
        services=_services(metrics, logs, spans),
        exported_at=datetime.now(UTC),
    )
    return header, SnapshotTables(metrics=metrics, logs=logs, spans=spans)


def _window(wide: pa.Table, incident_id: IncidentId) -> TimeWindow:
    """The case's time range, capped and then trimmed unevenly.

    The dataset centres every case on the injection, so keeping the full range would give it away. The
    trim is derived from the incident id and never from `inject_time`.
    """
    bounds = pc.min_max(wide[TIME_COLUMN]).as_py()
    first = datetime.fromtimestamp(bounds["min"], UTC)
    last = min(datetime.fromtimestamp(bounds["max"], UTC), first + MAX_WINDOW)
    digest = hashlib.sha256(incident_id.encode()).digest()
    head, tail = _fraction(_LARGE_TRIM, digest[0]), _fraction(_SMALL_TRIM, digest[1])
    if digest[2] % 2:
        head, tail = tail, head
    seconds = (last - first).total_seconds()
    return TimeWindow(
        start=first + timedelta(seconds=round(seconds * head)),
        end=last - timedelta(seconds=round(seconds * tail)),
    )


def _fraction(bounds: tuple[float, float], byte: int) -> float:
    low, high = bounds
    return low + (high - low) * byte / _BYTE_MAX


def _metrics_long(wide: pa.Table, window: TimeWindow) -> pa.Table:
    """One row per sample; the metric keeps RCAEval's raw name (mapping to `MetricName` comes later)."""
    times = wide[TIME_COLUMN]
    inside = pc.and_(
        pc.greater_equal(times, window.start.timestamp()), pc.less(times, window.end.timestamp())
    )
    rows = wide.filter(inside)
    stamps = pc.multiply(rows[TIME_COLUMN], 1_000_000).cast(METRICS_SCHEMA.field("ts").type)
    parts = [_series(stamps, name, rows[name]) for name in rows.column_names if name != TIME_COLUMN]
    return pa.concat_tables(parts)


def _series(stamps: pa.ChunkedArray, raw_name: str, values: pa.ChunkedArray) -> pa.Table:
    service, metric = raw_name.rsplit("_", 1)
    size = len(stamps)
    table = pa.table(
        [
            stamps,
            pa.repeat(service, size),
            pa.repeat(metric, size),
            values.cast(pa.float64()),
            pa.repeat(json.dumps({_LABEL_KEY: raw_name}), size),
        ],
        schema=METRICS_SCHEMA,
    )
    return table.filter(pc.invert(pc.is_nan(table["value"])))


def _read_events(case_dir: Path, window: TimeWindow, memory_limit: str) -> tuple[pa.Table, pa.Table]:
    bounds = [window.start, window.end]
    connection = duckdb.connect(":memory:", config={"memory_limit": memory_limit})
    try:
        logs_params = [MAX_MESSAGE_CHARS, str(case_dir / "logs.parquet"), *bounds]
        logs = connection.sql(_LOGS_SQL, params=logs_params).to_arrow_table()
        spans_params = [str(case_dir / "traces.parquet"), *bounds]
        spans = connection.sql(_SPANS_SQL, params=spans_params).to_arrow_table()
    finally:
        connection.close()
    return logs, spans


def _services(*tables: pa.Table) -> list[str]:
    names: set[str] = set()
    for table in tables:
        names.update(pc.unique(table["service"]).to_pylist())
    return sorted(names)

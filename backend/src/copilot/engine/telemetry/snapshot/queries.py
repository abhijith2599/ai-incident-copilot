"""SQL for the snapshot provider. Every value is a bound parameter, including the Parquet path."""

from typing import Final

# params: bucket seconds, origin, file, service, metric, start, end, limit
METRIC_RANGE: Final = """
SELECT time_bucket(INTERVAL (?) SECOND, ts, ?::TIMESTAMPTZ) AS bucket, avg(value)
FROM read_parquet(?)
WHERE service = ? AND metric = ? AND ts >= ? AND ts < ?
GROUP BY bucket ORDER BY bucket LIMIT ?
"""

# params: file, service, start, end, level spellings, level spellings, contains, contains, limit
SEARCH_LOGS: Final = """
SELECT ts, service, level, message, trace_id, attributes
FROM read_parquet(?)
WHERE service = ? AND ts >= ? AND ts < ?
  AND (?::VARCHAR[] IS NULL OR list_contains(?, upper(level)))
  AND (?::VARCHAR IS NULL OR contains(lower(message), lower(?)))
ORDER BY ts LIMIT ?
"""

# params: file, service, start, end, min_duration, min_duration, errors_only, limit
# A trace's start is its earliest span; its duration is the root span's (longest span when no root exists).
TRACE_IDS: Final = """
SELECT trace_id
FROM read_parquet(?)
GROUP BY trace_id
HAVING bool_or(service = ?) AND min(start) >= ? AND min(start) < ?
  AND (?::DOUBLE IS NULL
       OR coalesce(max(duration_ms) FILTER (WHERE parent_span_id IS NULL), max(duration_ms)) >= ?)
  AND (NOT ?::BOOLEAN OR bool_or(error))
ORDER BY min(start), trace_id LIMIT ?
"""

# params: file, trace ids, max spans per trace. The root span ranks first so the cap never drops it;
# `total` is the trace's true span count.
SPANS_OF_TRACES: Final = """
SELECT trace_id, span_id, parent_span_id, service, operation, start, duration_ms, error, attributes,
       count(*) OVER (PARTITION BY trace_id) AS total
FROM read_parquet(?)
WHERE list_contains(?, trace_id)
QUALIFY row_number() OVER (
    PARTITION BY trace_id ORDER BY parent_span_id IS NOT NULL, start, span_id
) <= ?
ORDER BY trace_id, start, span_id
"""

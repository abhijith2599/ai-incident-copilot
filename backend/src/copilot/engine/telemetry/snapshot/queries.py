"""SQL for the snapshot provider. Every value is a bound parameter, including the Parquet path."""

from typing import Final

# params: file, service, metric, start, end
METRIC_SAMPLES: Final = """
SELECT ts, value
FROM read_parquet(?)
WHERE service = ? AND metric = ? AND ts >= ? AND ts < ?
ORDER BY ts
"""

# params: file, service, metric
HAS_SERIES: Final = """
SELECT 1 FROM read_parquet(?) WHERE service = ? AND metric = ? LIMIT 1
"""

# params: file, service, start, end, level spellings, level spellings, contains, contains, contains
MATCHING_LINES: Final = """
SELECT ts, service, level, message, trace_id, attributes
FROM read_parquet(?)
WHERE service = ? AND ts >= ? AND ts < ?
  AND (?::VARCHAR[] IS NULL OR list_contains(?, upper(level)))
  AND (?::VARCHAR IS NULL
       OR contains(lower(message), lower(?))
       OR contains(lower(coalesce(json_extract_string(attributes, '$.exception'), '')), lower(?)))
"""

# params: those of MATCHING_LINES, limit
SEARCH_LOGS: Final = f"{MATCHING_LINES}ORDER BY ts, message, coalesce(trace_id, ''), attributes LIMIT ?"

# params: file, service, start, end, level spellings
LINES_AT_LEVELS: Final = """
SELECT ts, service, level, message, trace_id, attributes
FROM read_parquet(?)
WHERE service = ? AND ts >= ? AND ts < ? AND list_contains(?, upper(level))
"""

# params: file, service, start, end
LEVEL_COUNTS: Final = """
SELECT level, count(*) FROM read_parquet(?) WHERE service = ? AND ts >= ? AND ts < ? GROUP BY level
"""

# The SQL form of `analysis.traces.is_noise`. params: file, first suffix, second suffix, statement
_SPANS: Final = """
WITH spans AS (
    SELECT * FROM read_parquet(?)
    WHERE NOT ends_with(operation, ?) AND NOT ends_with(operation, ?)
      AND NOT (contains(attributes, '"db.statement"')
               AND starts_with(coalesce(json_extract_string(attributes, '$."db.statement"'), ''), ?))
)
"""


def _over_spans(query: str) -> str:
    return f"{_SPANS}{query}"


# params: spans, service, start, end, min_duration, min_duration, errors_only, limit
# A trace starts with its earliest span and lasts as long as its earliest root span (its earliest span when no
# root exists), as in `analysis.traces.summarise`. `total` counts the matches before the limit.
TRACE_IDS: Final = _over_spans("""
, traces AS (
    SELECT trace_id, min(start) AS started, bool_or(service = ?) AS touches, bool_or(error) AS failed,
           arg_min(duration_ms, (parent_span_id IS NOT NULL, start, span_id)) AS duration
    FROM spans GROUP BY trace_id
)
SELECT trace_id, count(*) OVER () AS total
FROM traces
WHERE touches AND started >= ? AND started < ?
  AND (?::DOUBLE IS NULL OR duration >= ?)
  AND (NOT ?::BOOLEAN OR failed)
ORDER BY duration DESC, started, trace_id LIMIT ?
""")

# params: spans, trace ids, max spans per trace. Ordered like `analysis.traces.summarise`, so the bound
# cuts the same spans.
SPANS_OF_TRACES: Final = _over_spans("""
SELECT trace_id, span_id, parent_span_id, service, operation, start, duration_ms, error, attributes
FROM spans
WHERE list_contains(?, trace_id)
QUALIFY row_number() OVER (
    PARTITION BY trace_id ORDER BY parent_span_id IS NOT NULL, start, span_id
) <= ?
ORDER BY trace_id
""")

# params: spans, trace ids
SPAN_COUNTS: Final = _over_spans("""
SELECT trace_id, service, count(DISTINCT span_id), bool_or(error)
FROM spans
WHERE list_contains(?, trace_id)
GROUP BY trace_id, service
""")

# params: spans, start, end. The spans of every trace that started in the window, trace by trace. Only calls
# keep their attributes: the graph needs no others, and they are most of the data.
SPANS_IN_WINDOW: Final = _over_spans("""
SELECT trace_id, span_id, parent_span_id, service, operation, spans.start, duration_ms, error,
       CASE WHEN contains(attributes, '"url.full"') OR contains(attributes, '"db.system"')
            THEN attributes END
FROM spans
JOIN (SELECT trace_id, min(start) AS started FROM spans GROUP BY trace_id) USING (trace_id)
WHERE started >= ? AND started < ?
ORDER BY trace_id
""")

# params: file, service
HAS_LINES: Final = """
SELECT 1 FROM read_parquet(?) WHERE service = ? LIMIT 1
"""

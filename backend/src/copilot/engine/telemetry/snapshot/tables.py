"""Turn telemetry models into the Arrow tables of a snapshot. The inverse of `rows`."""

import json
from collections.abc import Iterable, Mapping
from typing import Final

import pyarrow as pa

from copilot.engine.telemetry.models import Attributes, LogRecord, MetricName, MetricPoint, Span
from copilot.engine.telemetry.snapshot.format import LOGS_SCHEMA, METRICS_SCHEMA, SPANS_SCHEMA

SeriesKey = tuple[str, MetricName]
_NO_LABELS: Final = "{}"  # every exported query aggregates its labels away


def metrics_table(series: Mapping[SeriesKey, Iterable[MetricPoint]]) -> pa.Table:
    """One row per sample, labelled with the service and metric of its series."""
    rows = [
        {
            "ts": point.ts,
            "service": service,
            "metric": metric.value,
            "value": point.value,
            "labels": _NO_LABELS,
        }
        for (service, metric), points in series.items()
        for point in points
    ]
    return pa.Table.from_pylist(rows, schema=METRICS_SCHEMA)


def logs_table(records: Iterable[LogRecord]) -> pa.Table:
    """One row per line, oldest first."""
    rows = [
        {**dict(record), "level": record.level.value, "attributes": _to_json(record.attributes)}
        for record in sorted(records, key=lambda record: record.ts)
    ]
    return pa.Table.from_pylist(rows, schema=LOGS_SCHEMA)


def spans_table(spans: Iterable[Span]) -> pa.Table:
    """One row per distinct span, oldest first.

    A trace is returned by every search that touches it, so the same span arrives several times.
    """
    unique = {(span.trace_id, span.span_id): span for span in spans}
    ordered = sorted(unique.values(), key=lambda span: (span.start, span.trace_id, span.span_id))
    rows = [{**dict(span), "attributes": _to_json(span.attributes)} for span in ordered]
    return pa.Table.from_pylist(rows, schema=SPANS_SCHEMA)


def _to_json(attributes: Attributes) -> str:
    return json.dumps(attributes, ensure_ascii=False)

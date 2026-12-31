"""Prometheus range queries."""

import math
from datetime import datetime
from typing import Final, Literal, NamedTuple

import httpx
from pydantic import BaseModel, Field

from copilot.engine.telemetry.limits import MIN_STEP_S
from copilot.engine.telemetry.models import MetricPoint, TimeWindow
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.http import HttpBackend, QueryParams
from copilot.engine.telemetry.sources.timestamps import UnixSeconds, from_unix_seconds, to_rfc3339

QUERY_RANGE_PATH: Final = "/api/v1/query_range"
QUERY_PATH: Final = "/api/v1/query"


FIRING: Final = 'ALERTS{alertstate="firing"}'
_OWN_LABELS: Final = frozenset({"__name__", "alertstate"})  # added by Prometheus to those of the alert


class FiringAlert(NamedTuple):
    """An alert by its labels, and the evaluation times at which it was firing, oldest first."""

    labels: dict[str, str]
    times: list[datetime]


class InstantSample(NamedTuple):
    """The value of one series at the time of the query; it may be NaN."""

    labels: dict[str, str]
    value: float


class _VectorSample(BaseModel):
    metric: dict[str, str]
    value: tuple[UnixSeconds, float]


class _Vector(BaseModel):
    result_type: Literal["vector"] = Field(alias="resultType")
    result: list[_VectorSample]


class _Series(BaseModel):
    metric: dict[str, str]
    values: list[tuple[UnixSeconds, float]]


class _Matrix(BaseModel):
    result_type: Literal["matrix"] = Field(alias="resultType")
    result: list[_Series]


class _Response[T: BaseModel](BaseModel):
    status: str
    error_type: str | None = Field(default=None, alias="errorType")
    data: T | None = None


class PrometheusSource:
    """Client for the Prometheus HTTP API."""

    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        """Use `client` for every request to `base_url`."""
        self._backend = HttpBackend("prometheus", client, base_url)

    async def range(self, promql: str, window: TimeWindow, step_s: int) -> list[MetricPoint]:
        """Samples of a single-series query in `window` (end exclusive), at least `MIN_STEP_S` apart.

        NaN and infinite samples are dropped: they mean "no value here" (for example 0/0 without traffic). The
        window cap and the minimum step keep the result under `MAX_POINTS`, so it is never truncated.
        """
        series = await self._matrix(promql, window.start, window.end, max(step_s, MIN_STEP_S))
        if len(series) > 1:
            raise source_error("prometheus", f"expected one series, got {len(series)}")
        return _to_points(series[0], window) if series else []

    async def firing(self, start: datetime, end: datetime) -> list[FiringAlert]:
        """Every alert that fired from `start` to `end`, resolved ones included, in steps of `MIN_STEP_S`."""
        return [
            FiringAlert(
                {name: value for name, value in series.metric.items() if name not in _OWN_LABELS},
                [from_unix_seconds(ts) for ts, _ in series.values],
            )
            for series in await self._matrix(FIRING, start, end, MIN_STEP_S)
        ]

    async def instant(self, promql: str, at: datetime) -> list[InstantSample]:
        """The value of every series of a query at one time."""
        params: QueryParams = {"query": promql, "time": to_rfc3339(at)}
        data = _data(await self._backend.get(QUERY_PATH, params, _Response[_Vector]))
        return [InstantSample(sample.metric, sample.value[1]) for sample in data.result]

    async def _matrix(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[_Series]:
        params: QueryParams = {
            "query": promql,
            "start": to_rfc3339(start),
            "end": to_rfc3339(end),
            "step": step_s,
        }
        return _data(await self._backend.get(QUERY_RANGE_PATH, params, _Response[_Matrix])).result


def _data[T: BaseModel](response: _Response[T]) -> T:
    if response.status != "success" or response.data is None:
        raise source_error("prometheus", f"query failed ({response.error_type or 'no data'})")
    return response.data


def _to_points(series: _Series, window: TimeWindow) -> list[MetricPoint]:
    points = [MetricPoint(ts=from_unix_seconds(ts), value=v) for ts, v in series.values if math.isfinite(v)]
    # Prometheus truncates `start` to the millisecond: compare at that precision or lose the first sample.
    # It also includes a sample at exactly `end`; every window here is half-open.
    start = window.start.replace(microsecond=window.start.microsecond // 1000 * 1000)
    return [point for point in points if start <= point.ts < window.end]

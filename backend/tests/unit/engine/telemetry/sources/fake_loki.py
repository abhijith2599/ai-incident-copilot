"""An in-memory Loki that honours start, end, limit and forward order, so pagination is tested for real."""

from typing import Any, NamedTuple

import httpx

MAX_CALLS = 50


class Entry(NamedTuple):
    ns: int
    line: str
    labels: tuple[tuple[str, str], ...] = ()


class FakeLoki:
    def __init__(self, entries: list[Entry]) -> None:
        self.entries = sorted(entries, key=lambda entry: entry.ns)
        self.requests: list[httpx.QueryParams] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        self.requests.append(params)
        assert len(self.requests) <= MAX_CALLS, "pagination does not terminate"
        start, end, limit = (int(params[name]) for name in ("start", "end", "limit"))
        hits = [entry for entry in self.entries if start <= entry.ns < end][:limit]
        return httpx.Response(200, json=streams(hits))


def streams(entries: list[Entry]) -> dict[str, Any]:  # raw Loki JSON
    grouped: dict[tuple[tuple[str, str], ...], list[list[str]]] = {}
    for entry in entries:
        grouped.setdefault(entry.labels, []).append([str(entry.ns), entry.line])
    result = [
        {"stream": {"service_name": "gateway", **dict(labels)}, "values": values}
        for labels, values in grouped.items()
    ]
    return {"status": "success", "data": {"resultType": "streams", "result": result, "stats": {}}}

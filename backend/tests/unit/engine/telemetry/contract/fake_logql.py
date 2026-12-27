"""Runs the LogQL that `live.logql` writes, so a wrong filter shows up without a Loki."""

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from copilot.engine.telemetry import LogRecord
from copilot.engine.telemetry.live.logql import SLIM_STAGES
from copilot.engine.telemetry.sources.timestamps import to_unix_ns
from tests.unit.engine.telemetry.contract.scenario import Scenario
from tests.unit.engine.telemetry.sources.fake_loki import Entry, streams

_LITERAL = r'"(?:[^"\\]|\\.)*"'
_SELECTOR = re.compile(rf"\{{service_name=~?({_LITERAL})\}}")
_SERVICES = re.compile(r'\{service_name=~"([a-z|-]+)"\}')
_TEMPLATE = re.compile(rf" \| label_format copilot_hit=({_LITERAL}) \| copilot_hit=\"1\" \| drop copilot_hit")
_CONDITION = re.compile(
    rf"\{{\{{if or \(contains ({_LITERAL}) \(lower __line__\)\) "
    rf"\(contains ({_LITERAL}) \(lower \.exception\)\)\}}\}}1\{{\{{end\}}\}}",
    re.DOTALL,
)
_LEVELS = re.compile(r" \| (\(.*\))")
_TERM = re.compile(rf"(\w+)(=~|!~)({_LITERAL})")


def loki_answer(scenario: Scenario, request: httpx.Request) -> httpx.Response:
    """Answer a range query, or an instant query that counts lines per level."""
    records, params = scenario.logs, request.url.params
    if (asked := _SERVICES.fullmatch(params["query"])) and "|" in asked[1]:
        return httpx.Response(200, json=streams(_signs_of_life(scenario, params)))
    if request.url.path.endswith("/query_range"):
        start, end = int(params["start"]), int(params["end"])
        found = [entry for entry in select(records, params["query"]) if start <= entry.ns < end]
        page = sorted(found, key=lambda e: e.ns, reverse=params["direction"] == "backward")
        return httpx.Response(200, json=streams(page[: int(params["limit"])]))
    match = re.fullmatch(r"sum by \((.+)\) \(count_over_time\((.+)\[(\d+)ms\]\)\)", params["query"])
    assert match is not None
    names, at = match[1].split(", "), int(params["time"])
    entries = [e for e in select(records, match[2]) if at - int(match[3]) * 1_000_000 < e.ns <= at]
    counts = Counter(tuple(dict(e.labels).get(name, "") for name in names) for e in entries)
    result = [
        {"metric": dict(zip(names, values, strict=True)), "value": [at / 1e9, str(count)]}
        for values, count in counts.items()
    ]
    return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


def select(records: Sequence[LogRecord], logql: str) -> list[Entry]:
    """The entries a query selects; an unknown stage fails the test."""
    selector = _SELECTOR.match(logql)
    assert selector is not None, logql
    service, rest = json.loads(selector[1]), logql[selector.end() :]
    entries = [_entry(record) for record in records if record.service == service]
    if template := _TEMPLATE.search(rest):
        condition = _CONDITION.fullmatch(json.loads(template[1]))
        assert condition is not None, rest
        in_line, in_exception = json.loads(condition[1]), json.loads(condition[2])
        entries = [
            entry
            for entry in entries
            if in_line in entry.line.lower()
            or in_exception in dict(entry.labels).get("exception", "").lower()
        ]
        rest = rest[: template.start()] + rest[template.end() :]
    if rest.endswith(SLIM_STAGES):
        rest = rest.removesuffix(SLIM_STAGES)
        entries = [entry._replace(labels=tuple(map(_slim, entry.labels))) for entry in entries]
    if levels := _LEVELS.fullmatch(rest):
        entries = [entry for entry in entries if _holds(levels[1], dict(entry.labels))]
        rest = ""
    assert rest == "", rest
    return entries


def _signs_of_life(scenario: Scenario, params: Mapping[str, str]) -> list[Entry]:
    """The first line any service wrote: a running system logs all the time."""
    start, end = int(params["start"]), int(params["end"])
    if scenario.outage and to_unix_ns(scenario.outage.start) <= start < to_unix_ns(scenario.outage.end):
        start = to_unix_ns(scenario.outage.end)
    return [Entry(start, "alive")] if start < end else []


def _slim(label: tuple[str, str]) -> tuple[str, str]:
    name, value = label
    return (name, re.sub(r"(?m)^    .*\n", "", value)) if name == "exception" else label


def _holds(expression: str, labels: Mapping[str, str]) -> bool:
    """Evaluate label filters joined by `and`, `or` and brackets; label patterns are anchored."""

    def term(match: re.Match[str]) -> str:
        found = re.fullmatch(json.loads(match[3]), labels.get(match[1], "")) is not None
        return str(found is (match[2] == "=~"))

    booleans = _TERM.sub(term, expression)
    assert re.fullmatch(r"(True|False|and|or|[() ])+", booleans), booleans
    return bool(eval(booleans))  # noqa: S307  # only the words checked above


def _entry(record: LogRecord) -> Entry:
    """The raw entry; an attribute named like a level label replaces it, and None leaves the label out."""
    level = record.level.value.lower()
    labels: dict[str, Any] = {"severity_text": level, "detected_level": level, **record.attributes}
    labels = {name: value for name, value in labels.items() if value is not None}
    labels["service_name"] = record.service
    if record.trace_id:
        labels["trace_id"] = record.trace_id
    return Entry(to_unix_ns(record.ts), record.message, tuple(sorted(labels.items())))

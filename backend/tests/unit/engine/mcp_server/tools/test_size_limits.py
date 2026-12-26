"""No data, however hostile, makes an answer longer than the limit or anything but valid JSON."""

import json
import random
from datetime import datetime
from typing import Any

import pytest

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.mcp_server.tools import MAX_CHARS
from copilot.engine.telemetry import (
    CommitDiff,
    DeployMarker,
    ErrorReport,
    ErrorSignature,
    LogLevel,
    LogRecord,
    MetricPoint,
    QueryResult,
    ServiceEdge,
    Span,
)
from copilot.engine.telemetry.analysis.traces import summarise
from tests.unit.engine.mcp_server.tools.calling import CALLS, text_of
from tests.unit.engine.mcp_server.tools.stub_provider import SERVICES, StubProvider, examples
from tests.unit.engine.telemetry.analysis.builders import at

# Quotes and backslashes double in JSON; the others are removed, multi-byte, or split lines.
ALPHABET = '"\\\n\t\x00\x1b\u202e\u200b\u2028漢\U0001f600ab @-+'
EVIL_LINE = "@@ -1 +1 @@\n"


class Chaos:
    """Random worst-case data for every query."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed)  # noqa: S311  # repeatable test data, not a secret

    def text(self, longest: int) -> str:
        if self._random.random() < 0.3:
            return '"' * longest
        return "".join(self._random.choices(ALPHABET, k=self._random.randint(1, longest)))

    def moment(self) -> datetime:
        return at(self._random.uniform(0, 1799))

    def service(self) -> str:
        return self._random.choice(sorted(SERVICES))

    def number(self) -> float:
        return self._random.choice([0, 1e-9, 1 / 3, 12345.678, 1e15])

    def log(self) -> LogRecord:
        attributes = {
            name: self.text(3000) for name in ("error", "detail", "upstream", "status", "exception")
        }
        return LogRecord(
            ts=self.moment(),
            service="payments",
            level=self._random.choice([LogLevel.WARN, LogLevel.ERROR]),
            message=self.text(2000),
            trace_id=self.text(500),
            attributes=attributes,
        )

    def signature(self) -> ErrorSignature:
        first, last = sorted([self.moment(), self.moment()])
        return ErrorSignature(
            level=LogLevel.ERROR,
            exception_type=self.text(500),
            example=self.text(300),
            app_frames=[self.text(900), self.text(900)],
            upstream=self.text(900),
            http_status=500,
            occurrences=10**9,
            lines=10**9,
            first_seen=first,
            last_seen=last,
            trace_ids=[self.text(900)] * 3,
        )

    def spans(self, count: int) -> list[Span]:
        return [
            Span(
                trace_id="3" * 32,
                span_id=str(n),
                parent_span_id=str(self._random.randint(0, count)) if n else None,
                service=self.service(),
                operation=self.text(900),
                start=self.moment(),
                duration_ms=self.number(),
                error=self._random.random() < 0.5,
                attributes={"error.type": self.text(900), "url.full": "x", "server.address": self.text(900)},
            )
            for n in range(count)
        ]

    def edge(self) -> ServiceEdge:
        first, last = sorted([self.moment(), self.moment()])
        return ServiceEdge(
            caller=self.service(),
            callee=self.service(),
            target=self.text(900),
            calls=10**9,
            errors=10**9,
            caller_p95_ms=self.number(),
            callee_p95_ms=self.number(),
            first_seen=first,
            last_seen=last,
        )

    def deploy(self) -> DeployMarker:
        return DeployMarker(
            service=self.service(),
            commit_sha="b2" * 20,
            previous_sha="a1" * 20,
            deployed_at=self.moment(),
            image=self.text(900),
            message=self.text(3000),
        )

    def diff(self) -> CommitDiff:
        files = [
            f"diff --git a/f{n} b/f{n}{self.text(900)}\n" + (EVIL_LINE + self.text(5000)) * 3
            for n in range(self._random.randint(0, 12))
        ]
        return CommitDiff(diff="".join(files), other_files=[self.text(900) for _ in range(50)])

    def provider(self) -> StubProvider:
        trace = summarise(self.spans(200))
        report = ErrorReport(
            signatures=[self.signature() for _ in range(30)], lines_by_level=dict.fromkeys(LogLevel, 10**9)
        )
        answers: dict[str, list[Any]] = {
            "metric_range": [MetricPoint(ts=at(15 * n), value=self.number()) for n in range(120)],
            "log_examples": examples([self.log() for _ in range(500)]).items,
            "error_signatures": [report],
            "process_starts": sorted(self.moment() for _ in range(500)),
            "traces": [trace] * 10,
            "trace": [trace],
            "service_graph": [self.edge() for _ in range(200)],
            "deploys": [self.deploy() for _ in range(100)],
            "commit_diff": [self.diff()],
        }
        return StubProvider(**{name: QueryResult[Any].ok(items) for name, items in answers.items()})


@pytest.mark.parametrize("seed", range(6))
async def test_answers_stay_small_and_valid(seed: int) -> None:
    provider = Chaos(seed).provider()
    for tool in ToolName:
        text = await text_of(provider, tool)
        assert len(text) <= MAX_CHARS, tool
        answer = json.loads(text)
        assert answer["status"] == "ok", tool
        assert answer["untrusted"] is True


async def test_every_call_is_covered() -> None:
    assert set(CALLS) == set(ToolName)

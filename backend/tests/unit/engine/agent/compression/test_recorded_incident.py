"""The public practice incident with all calls of the plan: small enough, and the decisive lines are there."""

import json
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import MAX_EVIDENCE_CHARS, AlertFacts, Connection, Evidence
from copilot.engine.mcp_server.contracts import CATALOGUE
from copilot.engine.mcp_server.tools import run_tool
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from tests.unit.engine.agent.compression.samples import Json, evidence
from tests.unit.engine.agent.parts import INCIDENT, RECORDED, recorded_run, tool_request

FAILING = "payments"
ADDRESS = "payments-upstream:18103"


class Collector:
    """Asks the tools directly, with windows in minutes from the start of the alert."""

    def __init__(self, provider: SnapshotProvider, alert: AlertFacts) -> None:
        self.items: list[Evidence] = []
        self._provider = provider
        self._alert = alert

    async def ask(self, tool: str, start: int | None = None, end: int = 3, **arguments: Any) -> Json:
        by_model = arguments.pop("by_model", False)
        if start is not None:
            times = {"start": start, "end": end}
            began = self._alert.starts_at
            arguments |= {key: (began + timedelta(minutes=at)).isoformat() for key, at in times.items()}
        request = tool_request(tool, **arguments)
        checked = CATALOGUE[request.tool].model_validate(request.arguments)
        answer = await run_tool(self._provider, request.tool, checked, self._provider.services)
        item = evidence(tool, answer.to_json(), by_model=by_model, **request.arguments)
        self.items.append(item.model_copy(update={"status": answer.status}))
        found: Json = json.loads(item.text)
        return found


async def first_round() -> tuple[Collector, AlertFacts]:
    alert = (await recorded_run()).alert
    collector = Collector(SnapshotProvider.open(RECORDED / INCIDENT), alert)
    ask = collector.ask
    await ask("error_rate", -10, service=alert.service)
    await ask("latency_p95", -10, service=alert.service)
    await ask("service_graph", -15, -5)
    await ask("service_graph", 0)
    changes = await ask("recent_deploys", -60)
    for service in sorted(SnapshotProvider.open(RECORDED / INCIDENT).services):
        await ask("error_signatures", -15, -5, service=service)
        await ask("error_signatures", -5, service=service)
        await ask("container_restarts", -15, service=service)
    slow = await ask("slow_traces", 0, service=alert.service, errors_only=True)
    await ask("get_trace", trace_id=slow["traces"][0]["trace_id"])
    for deploy in changes["deploys"]:
        await ask("diff", service=deploy["service"], commit=deploy["commit"])
    return collector, alert


def decisive_lines(text: str) -> Sequence[bool]:
    lines = text.splitlines()
    return [
        any(" ERROR x105 " in line and '"KeyError: -1"' in line and "round_amount" in line for line in lines),
        any(ADDRESS in line and "failed 74/137 (0/425)" in line for line in lines),
        any(f"01:35:22 {FAILING} commit 6a60ab9e3ee2" in line for line in lines),
        any("container_restarts payments" in line and "01:34:10, 01:35:28" in line for line in lines),
        any("divmod(amount.scaleb(2), 1)" in line for line in lines),
        any("covers only 01:21:50-01:39:50" in line for line in lines),
    ]


async def test_the_first_round_fits_whole() -> None:
    collector, alert = await first_round()
    result = compress(collector.items, alert, MAX_EVIDENCE_CHARS)

    assert result.dropped == ()
    assert all(decisive_lines(result.text))
    assert len(result.text) < sum(len(item.text) for item in collector.items) / 2
    connections = {connection for item in result.shown for connection in item.connections}
    # The logs name this upstream without its port.
    assert Connection(service="orders", address=ADDRESS) in connections
    assert not any(connection.address == "payments-upstream" for connection in connections)


async def test_a_second_round_keeps_its_answers_and_the_decisive_lines() -> None:
    collector, alert = await first_round()
    known = len(collector.items)
    for tool in ("log_errors", "cpu_cores", "latency_p95", "slow_traces"):
        await collector.ask(tool, -15, service=FAILING, by_model=True)
    result = compress(collector.items, alert, MAX_EVIDENCE_CHARS)

    assert len(result.text) <= MAX_EVIDENCE_CHARS
    assert {item.evidence_id for item in collector.items[known:]} <= result.shown_ids
    assert all(decisive_lines(result.text))
    assert result.dropped

"""Walk from an alert to its cause with nothing but the evidence tools.

It checks the tools, not a diagnosis: every next call uses only the alert and what earlier answers show, as a
careful engineer would do, and it prints the size of each answer and the evidence it held.

Exit codes: 0 evidence found within the size budget, 1 not found or too large, 2 bad arguments.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

from copilot.engine.mcp_server.contracts import CATALOGUE, ToolName
from copilot.engine.mcp_server.tools import run_tool
from copilot.engine.telemetry.models import Alert, TimeWindow
from copilot.engine.telemetry.provider import TelemetryProvider
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.walk_reading import (
    MARGIN,
    CostlyStep,
    Json,
    Rise,
    costliest_step,
    earlier_time_between,
    edge_to,
    failed_calls,
    find_rise,
    iso,
    time_between,
)

MAX_WALK_CHARS: Final = 24_000
MAX_HOPS: Final = 6
MIN_CALLS: Final = 20  # below that, one stray request is the p95
MAX_SLOW_STEPS: Final = 3  # different ones to look into
BEFORE: Final = timedelta(minutes=10)
AFTER: Final = timedelta(minutes=3)
DEPLOY_LOOKBACK: Final = timedelta(minutes=15)
EXPLAINING_SHARE: Final = 0.5  # of the added time
SMALLEST_RISE: Final = {ToolName.ERROR_RATE: 0.01, ToolName.LATENCY_P95: 50}  # share of requests, ms

ToolCaller = Callable[[ToolName, Json], Awaitable[str]]


@dataclass
class Walk:
    """The calls made so far and what they showed."""

    call: ToolCaller
    calls: list[tuple[str, int]] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    component: str | None = None
    _answers: dict[str, Json] = field(default_factory=dict)

    @property
    def chars(self) -> int:
        """The size of all answers together."""
        return sum(size for _, size in self.calls)

    async def ask(self, tool: ToolName, **arguments: Any) -> Json:
        """Call a tool and note the size of its answer. The same question is asked only once."""
        shown = f"{tool.value} " + " ".join(f"{name}={value}" for name, value in arguments.items())
        if shown not in self._answers:
            text = await self.call(tool, arguments)
            self.calls.append((shown, len(text)))
            self._answers[shown] = json.loads(text)
        return self._answers[shown]


@dataclass(frozen=True)
class Focus:
    """The time around the start of the problem."""

    rise: Rise
    end: datetime

    def since(self, before: timedelta) -> Json:
        """A window, as tool arguments, that starts `before` the onset."""
        return {"start": iso(self.rise.onset - before), "end": iso(self.end)}

    def before(self) -> Json:
        """The time before the problem, without the minutes in which the metric may lag behind."""
        return {"start": iso(self.rise.onset - BEFORE), "end": iso(self.rise.onset - MARGIN)}


async def walk(call: ToolCaller, alert: Alert) -> Walk:
    """Follow the alert: when did it start, which service fails first, what changed there.

    `component` stays None when the evidence does not hold.
    """
    steps = Walk(call)
    service = alert.labels["service"]
    is_slow = "latency" in alert.name.lower()
    rise = await _confirm_rise(
        steps, ToolName.LATENCY_P95 if is_slow else ToolName.ERROR_RATE, service, alert
    )
    if rise is None:
        return steps
    focus = Focus(rise, alert.starts_at + AFTER)
    origin = await _follow_failures(steps, service, focus)
    if origin is None and is_slow:
        origin = await _follow_time(steps, service, focus, alert)
    if origin is not None:
        await _look_for_change(steps, origin, focus)
    return steps


async def _confirm_rise(steps: Walk, tool: ToolName, service: str, alert: Alert) -> Rise | None:
    window = {"start": iso(alert.starts_at - BEFORE), "end": iso(alert.starts_at + AFTER)}
    answer = await steps.ask(tool, service=service, **window)
    if "series" not in answer:
        steps.evidence.append(f"{tool.value} of {service} is unknown: {answer['reason']}")
        return None
    rise = find_rise(answer["series"], alert.starts_at, SMALLEST_RISE[tool])
    if rise is None:
        steps.evidence.append(f"{tool.value} of {service} does not rise before the alert")
        return None
    steps.evidence.append(
        f"{tool.value} of {service} rises from {rise.before} to {rise.level} at {iso(rise.onset)}"
    )
    return rise


async def _follow_failures(steps: Walk, service: str, focus: Focus) -> str | None:
    """Go from service to the upstream it blames until one fails in its own code."""
    edges: list[Json] | None = None
    for _ in range(MAX_HOPS):
        answer = await steps.ask(ToolName.ERROR_SIGNATURES, service=service, **focus.since(MARGIN))
        groups = answer.get("groups", [])
        own = next((group for group in groups if group.get("app_frames")), None)
        if own is not None:
            steps.component = service
            steps.evidence.append(
                f"{service} fails in its own code: {own['example']} at {own['app_frames'][0]}, "
                f"{own['occurrences']} times since {own['first_seen']}"
            )
            _note_failing_addresses(steps, service, edges or [])
            return service
        blamed = next((group["upstream"] for group in groups if group.get("upstream")), None)
        if blamed is None:
            return None
        if edges is None:
            graph = await steps.ask(ToolName.SERVICE_GRAPH, **focus.since(MARGIN))
            edges = graph.get("edges", [])
        edge = edge_to(edges, service, blamed)
        if edge is None or not failed_calls(edge) or not edge.get("callee"):
            steps.evidence.append(f"{service} blames {blamed}, but no traced call confirms it")
            return None
        steps.evidence.append(f"{service} blames {blamed}, where {edge['callee']} answers")
        service = edge["callee"]
    return None


def _note_failing_addresses(steps: Walk, service: str, edges: Iterable[Json]) -> None:
    for edge in edges:
        failures = failed_calls(edge)
        if edge["caller"] == service and failures and edge.get("target"):
            steps.evidence.append(
                f"{service} -> {edge['target']}: {failures}, first used {edge['first_seen']}"
            )


async def _follow_time(steps: Walk, service: str, focus: Focus, alert: Alert) -> str | None:
    """Without failures, find what takes the time.

    The slowest requests may be stray ones. So a call counts only when it became slower for all requests, and
    time in a service's own code counts only when no call does.
    """
    answer = await steps.ask(ToolName.SLOW_TRACES, service=service, **focus.since(MARGIN))
    looked_at: list[tuple[str, str | None]] = []
    for slow in answer.get("traces", []):
        gap = slow.get("widest_gap") or {}
        if (gap.get("caller"), gap.get("target")) in looked_at:
            continue
        step = await _costly_step(steps, slow, focus)
        if step is None or (step.service, step.target) in looked_at:
            continue
        looked_at.append((step.service, step.target))
        if step.target is not None and (callee := await _confirm_slow_call(steps, step, focus)):
            return callee
        if len(looked_at) == MAX_SLOW_STEPS:
            break
    own = next((name for name, target in looked_at if target is None), None)
    return None if own is None else await _confirm_own_time(steps, own, service, alert)


async def _costly_step(steps: Walk, slow: Json, focus: Focus) -> CostlyStep | None:
    trace = await steps.ask(ToolName.GET_TRACE, trace_id=slow["trace_id"])
    if "spans" not in trace:
        steps.evidence.append(f"trace {slow['trace_id']} is unknown: {trace['reason']}")
        return None
    step = costliest_step(trace["spans"])
    added_ms = max(slow["duration_ms"] - focus.rise.before, focus.rise.size)
    if step is None or step.own_ms < added_ms * EXPLAINING_SHARE:
        steps.evidence.append(f"no single step explains the slow trace {slow['trace_id']}")
        return None
    did = "spends {} ms in its own code" if step.target is None else f"loses {{}} ms calling {step.target}"
    steps.evidence.append(f"slow trace: {step.service} {did.format(step.own_ms)}")
    return step


async def _confirm_own_time(steps: Walk, service: str, alerted: str, alert: Alert) -> str | None:
    if service == alerted:
        steps.evidence.append(f"only the alert itself says that {service} is slow in general")
        return None
    if await _confirm_rise(steps, ToolName.LATENCY_P95, service, alert) is None:
        return None
    steps.component = service
    return service


async def _confirm_slow_call(steps: Walk, step: CostlyStep, focus: Focus) -> str | None:
    """A slow call counts when the time between its two sides grew by most of the rise, for all requests."""
    name = f"{step.service} -> {step.target}"
    graph = await steps.ask(ToolName.SERVICE_GRAPH, **focus.since(MARGIN))
    earlier = await steps.ask(ToolName.SERVICE_GRAPH, **focus.before())
    edge = edge_to(graph.get("edges", []), step.service, step.target or "")
    then = earlier_time_between(earlier, step.service, step.target or "")
    if edge is None or then is None or edge["calls"] < MIN_CALLS:
        steps.evidence.append(f"{name}: too little is known about its calls to blame it")
        return None
    now = time_between(edge)
    steps.evidence.append(
        f"{name}: p95 between both sides {then} ms before, {now} ms after, {edge['calls']} calls"
    )
    if now - then < focus.rise.size * EXPLAINING_SHARE:
        steps.evidence.append(f"{name}: ruled out, that does not explain the rise")
        return None
    steps.component = name
    callee: str = edge.get("callee", step.service)
    return callee


async def _look_for_change(steps: Walk, service: str, focus: Focus) -> None:
    restarts = await steps.ask(ToolName.CONTAINER_RESTARTS, service=service, **focus.since(MARGIN))
    starts = restarts.get("process_starts", "unknown")
    steps.evidence.append(f"process starts of {service}: {starts or 'none'}")
    answer = await steps.ask(ToolName.RECENT_DEPLOYS, **focus.since(DEPLOY_LOOKBACK))
    if "deploys" not in answer:
        steps.evidence.append(f"deploys are unknown: {answer['reason']}")
        return
    deploy = next((deploy for deploy in answer["deploys"] if deploy["service"] == service), None)
    if deploy is None:
        steps.evidence.append(f"no deploy of {service} since {answer['window']['start']}")
        return
    steps.evidence.append(f"{service} was deployed at {deploy['deployed_at']}: {deploy['message']}")
    change = await steps.ask(ToolName.DIFF, service=service, commit=deploy["commit"])
    steps.evidence.append(f"the deploy changed {', '.join(change.get('files', ['nothing known']))}")


def direct_caller(provider: TelemetryProvider) -> ToolCaller:
    """Call the tools in this process, with every service allowed."""

    async def call(tool: ToolName, arguments: Json) -> str:
        checked = CATALOGUE[tool].model_validate(arguments)
        return (await run_tool(provider, tool, checked, provider.services)).to_json()

    return call


async def walk_snapshot(folder: Path) -> Walk:
    """Walk from the alert of one snapshot."""
    provider = SnapshotProvider.open(folder)
    started_at = provider.manifest.started_at
    alerts = await provider.alerts(TimeWindow.around(started_at, minutes=1))
    return await walk(direct_caller(provider), alerts.items[0])


def main(argv: list[str]) -> int:
    """Walk every given snapshot; return the process exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("snapshots", nargs="+", type=Path, help="snapshot directories")
    is_good = True
    for folder in parser.parse_args(argv).snapshots:
        steps = asyncio.run(walk_snapshot(folder))
        print(f"\n{folder.name}: {len(steps.calls)} calls, {steps.chars} characters")
        for shown, size in steps.calls:
            print(f"  {size:>5}  {shown}")
        print(f"  component: {steps.component}")
        for line in steps.evidence:
            print(f"  - {line}")
        is_good = is_good and steps.component is not None and steps.chars <= MAX_WALK_CHARS
    return 0 if is_good else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

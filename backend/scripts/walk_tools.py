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
    edge_to,
    failed_calls,
    find_rise,
    iso,
)

MAX_WALK_CHARS: Final = 24_000
MAX_HOPS: Final = 6
MAX_SLOW_CALLS: Final = 3  # different ones to look into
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
    """Without failures, find the step that takes the time.

    The slowest request may be a stray one, so a step that doesn't explain the rise for all requests is ruled
    out, and the slowest request that waited for something else is next.
    """
    answer = await steps.ask(ToolName.SLOW_TRACES, service=service, **focus.since(MARGIN))
    ruled_out: set[tuple[str, str] | None] = set()
    for slow in answer.get("traces", []):
        gap = slow.get("widest_gap")
        call = (gap["caller"], gap["target"]) if gap else None
        if call in ruled_out:
            continue
        found = await _explain(steps, slow, focus, alert)
        if found is not None:
            return found
        ruled_out.add(call)
        if len(ruled_out) == MAX_SLOW_CALLS:
            break
    return None


async def _explain(steps: Walk, slow: Json, focus: Focus, alert: Alert) -> str | None:
    """The service to look into when the costliest step of one trace is slow for all requests."""
    trace = await steps.ask(ToolName.GET_TRACE, trace_id=slow["trace_id"])
    step = costliest_step(trace.get("spans", []))
    added_ms = slow["duration_ms"] - focus.rise.before
    if step is None or step.own_ms < added_ms * EXPLAINING_SHARE:
        steps.evidence.append(f"no single step explains the slow trace {slow['trace_id']}")
        return None
    if step.target is not None:
        return await _confirm_slow_call(steps, step, focus)
    steps.evidence.append(f"slow trace: {step.service} spends {step.own_ms} ms in its own code")
    if await _confirm_rise(steps, ToolName.LATENCY_P95, step.service, alert) is None:
        return None
    steps.component = step.service
    return step.service


async def _confirm_slow_call(steps: Walk, step: CostlyStep, focus: Focus) -> str | None:
    """A slow call counts when the time between both sides explains most of the rise for all requests."""
    target = step.target or ""
    steps.evidence.append(f"slow trace: {step.service} loses {step.own_ms} ms calling {target}")
    graph = await steps.ask(ToolName.SERVICE_GRAPH, **focus.since(MARGIN))
    edge = edge_to(graph.get("edges", []), step.service, target)
    if edge is None:
        steps.evidence.append(f"{step.service} -> {target}: not in the service graph")
        return None
    caller_ms, callee_ms = edge.get("caller_p95_ms", 0), edge.get("callee_p95_ms", 0)
    steps.evidence.append(
        f"all {edge['calls']} calls on it: p95 {caller_ms} ms at the caller, "
        f"{callee_ms} ms at {edge.get('callee', 'the other side')}, {edge['errors']} errors"
    )
    if caller_ms - callee_ms < focus.rise.size * EXPLAINING_SHARE:
        steps.evidence.append(f"{step.service} -> {target}: ruled out, the other calls are not slow")
        return None
    steps.component = f"{step.service} -> {target}"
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

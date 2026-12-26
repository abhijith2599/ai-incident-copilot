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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from copilot.engine.mcp_server.contracts import CATALOGUE, ToolName
from copilot.engine.mcp_server.tools import run_tool
from copilot.engine.telemetry.models import Alert, TimeWindow
from copilot.engine.telemetry.provider import TelemetryProvider
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider

MAX_WALK_CHARS: Final = 24_000
MAX_HOPS: Final = 6
BEFORE: Final = timedelta(minutes=10)
AFTER: Final = timedelta(minutes=3)
MARGIN: Final = timedelta(minutes=2)
DEPLOY_LOOKBACK: Final = timedelta(minutes=15)
ELEVATED_SHARE: Final = 0.25  # of the level around the alert

Json = dict[str, Any]  # a parsed answer, whose shape depends on the tool
ToolCaller = Callable[[ToolName, Json], Awaitable[str]]


@dataclass
class Walk:
    """The calls made so far and what they showed."""

    call: ToolCaller
    calls: list[tuple[str, int]] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    component: str | None = None

    @property
    def chars(self) -> int:
        """The size of all answers together."""
        return sum(size for _, size in self.calls)

    async def ask(self, tool: ToolName, **arguments: Any) -> Json:
        """Call a tool and note the size of its answer."""
        text = await self.call(tool, arguments)
        shown = " ".join(f"{name}={value}" for name, value in arguments.items())
        self.calls.append((f"{tool.value} {shown}", len(text)))
        answer: Json = json.loads(text)
        return answer


@dataclass(frozen=True)
class Focus:
    """The time around the start of the problem, as tool arguments."""

    onset: datetime
    end: datetime

    def since(self, before: timedelta) -> Json:
        """A window that starts `before` the onset."""
        return {"start": _iso(self.onset - before), "end": _iso(self.end)}


async def walk(call: ToolCaller, alert: Alert) -> Walk:
    """Follow the alert: when did it start, which service fails first, what changed there."""
    steps = Walk(call)
    service = alert.labels["service"]
    focus = await _find_onset(steps, alert, service)
    origin = await _follow_failures(steps, service, focus)
    if origin is None:
        origin = await _follow_time(steps, service, focus)
    if origin is not None:
        await _look_for_change(steps, origin, focus)
    return steps


async def _find_onset(steps: Walk, alert: Alert, service: str) -> Focus:
    tool = ToolName.LATENCY_P95 if "latency" in alert.name.lower() else ToolName.ERROR_RATE
    window = {"start": _iso(alert.starts_at - BEFORE), "end": _iso(alert.starts_at + AFTER)}
    answer = await steps.ask(tool, service=service, **window)
    points = [(_at(clock, alert.starts_at), value) for clock, value in answer["series"]["points"]]
    level = max(value for at, value in points if at >= alert.starts_at - MARGIN)
    onset = alert.starts_at
    for at, value in reversed(points):
        if at <= alert.starts_at and value < level * ELEVATED_SHARE:
            break
        onset = min(onset, at)
    steps.evidence.append(f"{tool.value} of {service} rises to {level} from {_iso(onset)}")
    return Focus(onset, alert.starts_at + AFTER)


async def _follow_failures(steps: Walk, service: str, focus: Focus) -> str | None:
    """Go from service to the upstream it blames until one fails in its own code."""
    graph: Json | None = None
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
            _note_failing_address(steps, service, graph)
            return service
        blamed = next((group["upstream"] for group in groups if group.get("upstream")), None)
        if blamed is None:
            return None
        graph = graph or await steps.ask(ToolName.SERVICE_GRAPH, **focus.since(MARGIN))
        callee = _callee_at(graph["edges"], service, blamed)
        if callee is None:
            return None
        steps.evidence.append(f"{service} blames {blamed}, where {callee} answers")
        service = callee
    return None


def _callee_at(edges: Iterable[Json], caller: str, address: str) -> str | None:
    hits = (edge for edge in edges if edge["caller"] == caller and edge.get("callee"))
    return next((edge["callee"] for edge in hits if edge.get("target", "").startswith(address)), None)


def _note_failing_address(steps: Walk, service: str, graph: Json | None) -> None:
    for edge in graph["edges"] if graph else []:
        if edge["caller"] == service and edge["errors"] and edge.get("target"):
            steps.evidence.append(
                f"{service} -> {edge['target']}: {edge['errors']} of {edge['calls']} calls fail, "
                f"first used {edge['first_seen']}"
            )


async def _follow_time(steps: Walk, service: str, focus: Focus) -> str | None:
    """Without failures, look for the call that takes the time."""
    answer = await steps.ask(ToolName.SLOW_TRACES, service=service, **focus.since(MARGIN))
    slowest = next((trace for trace in answer.get("traces", []) if trace.get("widest_gap")), None)
    if slowest is None:
        return None
    gap = slowest["widest_gap"]
    steps.component = f"{gap['caller']} -> {gap['target']}"
    steps.evidence.append(
        f"slowest trace: {gap['caller']} waits {gap['caller_ms']} ms for {gap['target']}, "
        f"which reports {gap.get('callee_ms')} ms"
    )
    trace = await steps.ask(ToolName.GET_TRACE, trace_id=slowest["trace_id"])
    steps.evidence.append(f"the trace has {trace['span_count']} spans, {len(trace['spans'])} shown")
    graph = await steps.ask(ToolName.SERVICE_GRAPH, **focus.since(MARGIN))
    edge = next(
        (e for e in graph["edges"] if (e["caller"], e.get("target")) == (gap["caller"], gap["target"])), None
    )
    if edge is None:
        return None
    steps.evidence.append(
        f"all {edge['calls']} calls on it: p95 {edge.get('caller_p95_ms')} ms at the caller, "
        f"{edge.get('callee_p95_ms')} ms at {edge.get('callee')}, {edge['errors']} errors"
    )
    callee: str | None = edge.get("callee")
    return callee


async def _look_for_change(steps: Walk, service: str, focus: Focus) -> None:
    restarts = await steps.ask(ToolName.CONTAINER_RESTARTS, service=service, **focus.since(MARGIN))
    starts = restarts.get("process_starts")
    steps.evidence.append(f"process starts of {service}: {starts if starts else 'none'}")
    answer = await steps.ask(ToolName.RECENT_DEPLOYS, **focus.since(DEPLOY_LOOKBACK))
    recent = [deploy for deploy in answer.get("deploys", []) if deploy["service"] == service]
    if not recent:
        steps.evidence.append(f"no deploy of {service} since {answer['window']['start']}")
        return
    deploy = recent[0]
    steps.evidence.append(f"{service} was deployed at {deploy['deployed_at']}: {deploy['message']}")
    change = await steps.ask(ToolName.DIFF, service=service, commit=deploy["commit"])
    steps.evidence.append(f"the deploy changed {', '.join(change.get('files', ['nothing known']))}")


def _at(clock: str, near: datetime) -> datetime:
    """The full time of a `HH:MM:SS` within half a day of `near`."""
    at = datetime.combine(near.date(), datetime.strptime(clock, "%H:%M:%S").time(), UTC)
    return min((at + timedelta(days=days) for days in (-1, 0, 1)), key=lambda moment: abs(moment - near))


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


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

"""What the first answers say about where to look closer."""

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, TypeGuard

from copilot.engine.agent.compression import read_answer
from copilot.engine.agent.compression.answers import Deploy, DeploysView, GraphView, MetricView, View
from copilot.engine.agent.compression.blocks import Answer
from copilot.engine.agent.compression.compare import (
    ComparedEdge,
    EdgeState,
    OwnTime,
    Pair,
    compare_edges,
    own_time,
    pair_up,
)
from copilot.engine.agent.compression.scene import baseline_end
from copilot.engine.agent.compression.series import usual_level
from copilot.engine.agent.contracts import AlertFacts, Evidence, ToolFailure
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN

MAX_DIFFS: Final = 3
_DIFFERENT: Final = frozenset({EdgeState.NEW, EdgeState.GONE, EdgeState.CHANGED})
_NAME_RE = re.compile(SERVICE_NAME_PATTERN)
_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class Overview:
    """The service graph now and before, and the deploys."""

    alert: AlertFacts
    edges: tuple[ComparedEdge, ...]
    minutes: tuple[float, float]  # the length of the window now and before
    deploys: tuple[Deploy, ...]
    alerted_ms: tuple[float, float] | None  # response time of the alerted service before and now

    @classmethod
    def of(cls, alert: AlertFacts, items: Iterable[Evidence | ToolFailure]) -> "Overview":
        """Read the answers of triage. What cannot be read counts as not there."""
        items = tuple(items)
        graphs = answers_of(items, GraphView)
        pair = pair_up(graphs, alert.starts_at)[0] if graphs else None
        latency = answers_of(items, MetricView, ToolName.LATENCY_P95)
        return cls(
            alert=alert,
            edges=compare_edges(pair) if pair else (),
            minutes=_minutes(pair),
            deploys=tuple(
                deploy for answer in answers_of(items, DeploysView) for deploy in answer.view.deploys
            ),
            alerted_ms=_level_and_last(latency[0].view, baseline_end(alert)) if latency else None,
        )

    @property
    def app_services(self) -> frozenset[str]:
        """Services that report their requests. Databases and caches do not.

        Telemetry can name anything a service, and these names go into tool calls and the prompt.
        """
        sides = [side for edge in self.edges for side in (edge.now, edge.before) if side]
        return frozenset(name for side in sides for name in (side.caller, side.callee) if _is_name(name))

    def own_time(self, service: str) -> OwnTime | None:
        """See `compare.own_time`. Nobody in the graph calls the entry point, but its metric is known."""
        return own_time(service, self.edges, self.alerted_ms if service == self.alert.service else None)

    def slower_by_themselves(self, services: Iterable[str]) -> list[str]:
        """The services whose own time grew, the largest growth first."""
        times = {name: self.own_time(name) for name in services}
        grown = {name: time.now - time.before for name, time in times.items() if time and time.has_grown}
        return sorted(grown, key=lambda name: (-grown[name], name))

    def databases_to_read(self, services: Collection[str]) -> list[str]:
        """The databases and caches among `services` whose connections deserve a look.

        Their calls changed, or a caller became slower by itself: waiting for a free connection counts as time
        of the caller, while the calls themselves stay fast.

        The graph knows only their address. Its host is the name of the service or shares a word with it that
        no other service has, as `users-db.internal:5432` does with `users-db`.
        """
        slow = set(self.slower_by_themselves(services))
        hosts = {
            _host(edge)
            for edge in self.edges
            if not callee_of(edge) and (edge.state in _DIFFERENT or caller_of(edge) in slow)
        }
        silent = sorted(set(services) - self.app_services)
        found = set(hosts) & set(silent)
        for name in silent:
            others = {word for other in services if other != name for word in _words(other)}
            if any(_words(host) & (_words(name) - others) for host in hosts):
                found.add(name)
        return sorted(found)

    def deploys_to_read(self, services: Collection[str]) -> list[Deploy]:
        """The deploys whose change is worth reading: before the alert first, then the newest."""

        def order(deploy: Deploy) -> tuple[bool, bool, float]:
            is_late = deploy.deployed_at > self.alert.starts_at
            return is_late, deploy.service not in services, -deploy.deployed_at.timestamp()

        return sorted(self.deploys, key=order)[:MAX_DIFFS]


def answers_of[V: View](
    items: Iterable[Evidence | ToolFailure], view: type[V], tool: ToolName | None = None
) -> list[Answer[V]]:
    """The readable answers of one kind."""
    found = (read_answer(item) for item in items if isinstance(item, Evidence) and item.status == "ok")
    answers = [answer for answer in found if answer and isinstance(answer.view, view)]
    return [answer for answer in answers if tool in (None, answer.item.request.tool)]


def _is_name(value: str | None) -> TypeGuard[str]:
    return value is not None and _NAME_RE.fullmatch(value) is not None


def _minutes(pair: Pair[GraphView] | None) -> tuple[float, float]:
    if pair is None:
        return 1, 1
    return pair.now.view.window.minutes, pair.before.view.window.minutes if pair.before else 1


def _level_and_last(view: MetricView, until: datetime) -> tuple[float, float] | None:
    level = usual_level(view, until)
    return None if level is None else (level, view.series.last.value)


def caller_of(edge: ComparedEdge) -> str | None:
    """Who called."""
    known = edge.now or edge.before
    return known.caller if known else None


def callee_of(edge: ComparedEdge) -> str | None:
    """Who answered. A service that is down reports nothing now, but it did before."""
    return next((side.callee for side in (edge.now, edge.before) if side and side.callee), None)


def _host(edge: ComparedEdge) -> str:
    known = edge.now or edge.before
    return ((known.target if known else None) or "").partition(":")[0].lower()


def _words(name: str) -> set[str]:
    return set(_WORD_RE.findall(name))

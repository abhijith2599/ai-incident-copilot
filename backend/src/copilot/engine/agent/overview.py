"""What the first answers say about where to look closer."""

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, NamedTuple, TypeGuard

from copilot.engine.agent.compression import read_answer
from copilot.engine.agent.compression.answers import Deploy, DeploysView, Edge, GraphView, MetricView, View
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

MAX_APP_SERVICES: Final = 6
MAX_SILENT_SERVICES: Final = 6
MAX_DIFFS: Final = 3
_DIFFERENT: Final = frozenset({EdgeState.NEW, EdgeState.GONE, EdgeState.CHANGED})
_NAME_RE = re.compile(SERVICE_NAME_PATTERN)
_WORD_RE = re.compile(r"[a-z0-9]+")


class Suspicion(NamedTuple):
    """How much points to a service. Compared from left to right, so failures count before time."""

    failures: float  # more per minute than before that its own failing calls do not explain
    gap_ms: float  # growth of the time between the two ends of one of its calls
    own_ms: float  # growth of its own time


@dataclass(frozen=True, slots=True)
class Selection:
    """The services to ask about, and those that there is no room for."""

    chosen: tuple[str, ...]
    skipped: tuple[str, ...]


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

    def select(self, known: Collection[str]) -> Selection:
        """The alerted service, the most suspicious others, and what reports no requests, like a database."""
        app = self.app_services | {self.alert.service}
        ranked = sorted(app, key=lambda name: (name != self.alert.service, *self._most_first(name), name))
        silent = sorted(set(known) - app)
        return Selection(
            chosen=tuple(sorted([*ranked[:MAX_APP_SERVICES], *silent[:MAX_SILENT_SERVICES]])),
            skipped=tuple(sorted([*ranked[MAX_APP_SERVICES:], *silent[MAX_SILENT_SERVICES:]])),
        )

    def suspicion(self, service: str) -> Suspicion:
        """What the graph says against one service."""
        served = sum(self._new_failures(edge) for edge in self.edges if _callee(edge) == service)
        passed_on = sum(self._new_failures(edge) for edge in self.edges if _caller(edge) == service)
        gaps = [_gap_growth(edge) for edge in self.edges if service in (_caller(edge), _callee(edge))]
        own = self.own_time(service)
        return Suspicion(
            failures=max(served - max(passed_on, 0), 0),
            gap_ms=max(gaps, default=0),
            own_ms=max(own.now - own.before, 0) if own else 0,
        )

    def own_time(self, service: str) -> OwnTime | None:
        """See `compare.own_time`. Nobody in the graph calls the entry point, but its metric is known."""
        return own_time(service, self.edges, self.alerted_ms if service == self.alert.service else None)

    def slower_by_themselves(self, services: Iterable[str]) -> list[str]:
        """The services whose own time grew."""
        return [name for name in services if (time := self.own_time(name)) and time.has_grown]

    def behind_changed_calls(self, services: Collection[str]) -> list[str]:
        """The databases and caches among `services` whose connections changed.

        The graph knows only their address. Its host is the name of the service or shares a word with it that
        no other service has, as `users-db.internal:5432` does with `users-db`.
        """
        hosts = {_host(edge) for edge in self.edges if not _callee(edge) and edge.state in _DIFFERENT}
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

    def _most_first(self, service: str) -> tuple[float, ...]:
        return tuple(-value for value in self.suspicion(service))

    def _new_failures(self, edge: ComparedEdge) -> float:
        now, before = self.minutes
        return _failures(edge.now) / now - _failures(edge.before) / before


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


def _caller(edge: ComparedEdge) -> str | None:
    known = edge.now or edge.before
    return known.caller if known else None


def _callee(edge: ComparedEdge) -> str | None:
    """Who answered. A service that is down reports nothing now, but it did before."""
    return next((side.callee for side in (edge.now, edge.before) if side and side.callee), None)


def _host(edge: ComparedEdge) -> str:
    known = edge.now or edge.before
    return ((known.target if known else None) or "").partition(":")[0].lower()


def _words(name: str) -> set[str]:
    return set(_WORD_RE.findall(name))


def _failures(edge: Edge | None) -> float:
    return edge.errors + edge.unsampled_errors if edge else 0


def _gap_growth(edge: ComparedEdge) -> float:
    now, before = _gap(edge.now), _gap(edge.before)
    return 0 if now is None or before is None else max(now - before, 0)


def _gap(edge: Edge | None) -> float | None:
    if edge is None or edge.caller_p95_ms is None or edge.callee_p95_ms is None:
        return None
    return edge.caller_p95_ms - edge.callee_p95_ms

"""What a renderer has to know besides its own answer."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from copilot.engine.agent.compression.answers import (
    ErrorGroup,
    ErrorsView,
    GraphView,
    SlowTracesView,
    TraceView,
    View,
)
from copilot.engine.agent.compression.blocks import Answer
from copilot.engine.agent.compression.compare import (
    compare_edges,
    is_incomplete,
    own_growth_is_small,
    pair_up,
)
from copilot.engine.agent.contracts import AlertFacts


@dataclass(frozen=True, slots=True)
class Scene:
    """The alert, and what all answers together say about addresses and services."""

    alert: AlertFacts
    addresses: Mapping[str, AbstractSet[str]]  # by calling service; empty when the lists are incomplete
    quiet: AbstractSet[str]  # services known to have neither active errors nor grown own time

    @classmethod
    def of(cls, alert: AlertFacts, answers: Sequence[Answer[Any]]) -> "Scene":
        """Any: answers of all tools."""
        graphs = _of_type(answers, GraphView)
        is_complete = bool(graphs) and not any(is_incomplete(graph.view) for graph in graphs)
        return cls(
            alert=alert,
            addresses=_addresses(answers) if is_complete else {},
            quiet=_quiet_services(_of_type(answers, ErrorsView), graphs, alert.starts_at),
        )

    @property
    def start(self) -> datetime:
        """When the alert began."""
        return self.alert.starts_at

    def full_address(self, service: str, upstream: str) -> str:
        """`upstream` with its port, which logs often leave out while the graph has it.

        Citations are compared exactly, so one connection must not have two names. With several ports nobody
        knows which one was meant, and the address stays as it was logged.
        """
        known = self.addresses.get(service, frozenset())
        with_port = [address for address in known if _host(address) == upstream]
        return with_port[0] if len(with_port) == 1 and upstream not in known else upstream


def is_active(group: ErrorGroup, alert_start: datetime) -> bool:
    """Whether it still happened after the alert began."""
    return group.last_seen >= alert_start


def _of_type[V: View](answers: Iterable[Answer[Any]], view: type[V]) -> list[Answer[V]]:
    return [answer for answer in answers if isinstance(answer.view, view)]


def _host(address: str) -> str | None:
    host, _, port = address.rpartition(":")
    return host if port.isdecimal() else None


def _addresses(answers: Iterable[Answer[Any]]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for service, address in _calls(answers):
        if address:
            found[service].add(address)
    return found


def _calls(answers: Iterable[Answer[Any]]) -> Iterable[tuple[str, str | None]]:
    for answer in answers:
        view = answer.view
        if isinstance(view, GraphView):
            yield from ((edge.caller, edge.target) for edge in view.edges)
        elif isinstance(view, TraceView):
            yield from ((step.service, step.target) for step in view.spans)
        elif isinstance(view, SlowTracesView):
            yield from ((t.widest_gap.caller, t.widest_gap.target) for t in view.traces if t.widest_gap)
            yield from (
                (t.error_origin.service, t.error_origin.target) for t in view.traces if t.error_origin
            )


def _quiet_services(
    errors: Iterable[Answer[ErrorsView]], graphs: Sequence[Answer[GraphView]], alert_start: datetime
) -> frozenset[str]:
    calm: set[str] = set()
    noisy: set[str] = set()
    for answer in errors:
        view = answer.view
        if answer.service is None or view.window.end <= alert_start:
            continue
        has_errors = any(is_active(group, alert_start) for group in view.groups)
        is_partial = view.truncated or view.omitted_groups or view.omitted_groups_at_least
        (noisy if has_errors or is_partial else calm).add(answer.service)
    if not graphs:
        return frozenset()
    edges = compare_edges(pair_up(graphs, alert_start)[0])
    return frozenset(service for service in calm - noisy if own_growth_is_small(service, edges))

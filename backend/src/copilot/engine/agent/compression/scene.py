"""What a renderer has to know besides its own answer."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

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
    own_time,
    pair_up,
)
from copilot.engine.agent.contracts import AlertFacts

# What breaks a service starts a few minutes before its alert, so the normal level is taken from earlier.
_BASELINE_ENDS: Final = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class Scene:
    """The alert, and what all answers together say about addresses and services."""

    alert: AlertFacts
    addresses: Mapping[str, AbstractSet[str]]  # by calling service; empty when the lists are incomplete
    quiet: AbstractSet[str]  # services known to have neither active errors nor grown own time
    before_window: tuple[datetime, datetime] | None  # the usual one of the answers from before the alert

    @classmethod
    def of(cls, alert: AlertFacts, answers: Sequence[Answer[Any]]) -> "Scene":
        """Any: answers of all tools."""
        graphs = _of_type(answers, GraphView)
        has_all = bool(graphs) and not any(is_incomplete(graph.view) for graph in graphs)
        return cls(
            alert=alert,
            addresses=_addresses(answers) if has_all else {},
            quiet=_quiet_services(_of_type(answers, ErrorsView), graphs, alert.starts_at),
            before_window=_before_window(answers, alert.starts_at),
        )

    @property
    def start(self) -> datetime:
        """When the alert began."""
        return self.alert.starts_at

    @property
    def baseline_end(self) -> datetime:
        """Until when everything counts as normal."""
        return baseline_end(self.alert)

    def full_address(self, service: str, upstream: str) -> str:
        """`upstream` with its port, which logs often leave out while the graph has it.

        Citations are compared exactly, so one connection must not have two names. With several ports nobody
        knows which one was meant, and the address stays as it was logged.
        """
        known = self.addresses.get(service, frozenset())
        with_port = [address for address in known if _host(address) == upstream]
        return with_port[0] if len(with_port) == 1 and upstream not in known else upstream


def baseline_end(alert: AlertFacts) -> datetime:
    """Until when everything counts as normal."""
    return alert.starts_at - _BASELINE_ENDS


def is_active(group: ErrorGroup, alert_start: datetime) -> bool:
    """Whether it still happened after the alert began."""
    return group.last_seen >= alert_start


def is_complete(view: ErrorsView) -> bool:
    """Whether a group that is not listed did not happen."""
    return not (view.truncated or view.omitted_groups or view.omitted_groups_at_least)


def _before_window(answers: Iterable[Answer[Any]], alert_start: datetime) -> tuple[datetime, datetime] | None:
    """The window of the first answer that can be compared with a later one."""
    windows = (answer.asked_window for answer in answers if isinstance(answer.view, ErrorsView | GraphView))
    return next((window for window in windows if window[1] <= alert_start), None)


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
        (noisy if has_errors or not is_complete(view) else calm).add(answer.service)
    if not graphs:
        return frozenset()
    edges = compare_edges(pair_up(graphs, alert_start)[0])
    times = {service: own_time(service, edges) for service in calm - noisy}
    return frozenset(service for service, time in times.items() if time and not time.has_grown)

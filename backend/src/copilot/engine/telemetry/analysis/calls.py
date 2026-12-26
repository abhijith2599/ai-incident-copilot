"""Outgoing calls of a trace, found from client spans and from parent links across services."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from copilot.engine.telemetry.models import Span

FAULT_PROXY: Final = "toxiproxy"  # a real system has none, so it must not show up as a component
# Only the calling side of a request records these (OpenTelemetry HTTP and database conventions).
_CLIENT_MARKS: Final = ("url.full", "db.system")
_HOSTS: Final = ("server.address", "net.peer.name")
_PORTS: Final = ("server.port", "net.peer.port")


@dataclass(frozen=True, slots=True)
class Call:
    """One call: `caller_ms` is what the client waited, `callee_ms` what the server says it worked."""

    caller: str
    callee: str | None
    target: str | None
    start: datetime
    error: bool
    caller_ms: float | None
    callee_ms: float | None


def names_proxy(name: str | None) -> bool:
    """Whether a service name or address gives away the fault proxy."""
    return name is not None and FAULT_PROXY in name.lower()


def target_of(span: Span) -> str | None:
    """`host:port` a client span called, as the caller knows it; None for any other span."""
    if not any(mark in span.attributes for mark in _CLIENT_MARKS):
        return None
    host = _first(span, _HOSTS)
    port = _first(span, _PORTS)
    if host is None or names_proxy(host):
        return None
    return host if port is None or host.endswith(f":{port}") else f"{host}:{port}"


def distinct(spans: Iterable[Span]) -> dict[str, Span]:
    """The spans by id, oldest first. When two share an id, always the same one is kept."""
    by_id: dict[str, Span] = {}
    for span in spans:
        rival = by_id.setdefault(span.span_id, span)
        if rival is not span:
            by_id[span.span_id] = min(rival, span, key=Span.model_dump_json)
    ordered = sorted(by_id.values(), key=lambda span: (span.start, span.span_id))
    return {span.span_id: span for span in ordered}


def calls_of(spans: Iterable[Span]) -> list[Call]:
    """The calls of one trace, oldest first.

    A callee whose parent span is missing is left out: nobody knows who called it.
    """
    unique = distinct(span for span in spans if not names_proxy(span.service))
    served: dict[str, list[Span]] = defaultdict(list)
    for span in unique.values():
        parent = unique.get(span.parent_span_id or "")
        if parent is not None and parent.service != span.service:
            served[parent.span_id].append(span)
    return [call for span in unique.values() for call in _calls_from(span, served[span.span_id])]


def _calls_from(span: Span, served: Sequence[Span]) -> list[Call]:
    target = target_of(span)
    if target is None:
        # The caller recorded no client span, so only the callee knows how the call went.
        return [Call(span.service, s.service, None, s.start, s.error, None, s.duration_ms) for s in served]
    if not served:
        return [Call(span.service, None, target, span.start, span.error, span.duration_ms, None)]
    return [
        Call(span.service, s.service, target, span.start, span.error, span.duration_ms, s.duration_ms)
        for s in served
    ]


def _first(span: Span, names: Iterable[str]) -> str | None:
    return next((str(value) for name in names if (value := span.attributes.get(name))), None)

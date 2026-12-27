"""Flatten OTLP JSON trace data into telemetry spans."""

import base64
import binascii
import string
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import Annotated, Any, Final, NotRequired

from pydantic import AfterValidator, BaseModel, Field
from typing_extensions import TypedDict

from copilot.engine.telemetry.models import Span
from copilot.engine.telemetry.sources.timestamps import UnixNs, from_unix_ns

NS_PER_MS: Final = 1_000_000
SERVICE_ATTRIBUTE: Final = "service.name"
UNKNOWN_SERVICE: Final = "unknown_service"  # the OpenTelemetry default when a resource has no name
_ERROR_CODES: Final = frozenset({2, "2", "STATUS_CODE_ERROR"})
_SCALARS: Final = frozenset({"stringValue", "boolValue", "doubleValue", "bytesValue"})
_TRACE_ID_BYTES: Final = 16
_SPAN_ID_BYTES: Final = 8
_HEX_DIGITS: Final = frozenset(string.hexdigits)
# Decides on a span from its name and a function that looks up one attribute.
SpanTest = Callable[[str, Callable[[str], Any]], bool]


def _hex_id(value: str, size: int) -> str:
    """Lower-case hex form of an id sent as hex (OTLP JSON) or base64 (plain protobuf JSON)."""
    if len(value) == size * 2 and _HEX_DIGITS.issuperset(value):
        return value.lower()
    try:
        raw = base64.b64decode(value, validate=True)
    except binascii.Error as exc:
        raise ValueError("id is neither hex nor base64") from exc
    if len(raw) != size:
        raise ValueError(f"id is not {size} bytes long")
    return raw.hex()


def _trace_id(value: str) -> str:
    return _hex_id(value, _TRACE_ID_BYTES)


def _span_id(value: str) -> str:
    return _hex_id(value, _SPAN_ID_BYTES)


def _parent_id(value: str) -> str | None:
    """A root span has no parent id, an empty one or all zeros, depending on the encoder."""
    parent = _hex_id(value, _SPAN_ID_BYTES) if value else ""
    return parent if parent.strip("0") else None


class _KeyValue(TypedDict):
    key: str
    value: NotRequired[dict[str, Any]]  # an OTLP value: exactly one of its fields is set


class _Resource(BaseModel):
    attributes: list[_KeyValue] = Field(default_factory=list)


class _Status(BaseModel):
    code: int | str = 0


class _Span(BaseModel):
    trace_id: Annotated[str, AfterValidator(_trace_id)] = Field(alias="traceId")
    span_id: Annotated[str, AfterValidator(_span_id)] = Field(alias="spanId")
    parent_span_id: Annotated[str, AfterValidator(_parent_id)] | None = Field(
        default=None, alias="parentSpanId"
    )
    name: str = ""
    start_ns: UnixNs = Field(alias="startTimeUnixNano")
    end_ns: UnixNs = Field(alias="endTimeUnixNano")
    attributes: list[_KeyValue] = Field(default_factory=list)
    status: _Status = Field(default_factory=_Status)


class _ScopeSpans(BaseModel):
    spans: list[_Span] = Field(default_factory=list)


class _ResourceSpans(BaseModel):
    resource: _Resource = Field(default_factory=_Resource)
    scope_spans: list[_ScopeSpans] = Field(default_factory=list, alias="scopeSpans")


class TracesData(BaseModel):
    """The OTLP `TracesData` message."""

    resource_spans: list[_ResourceSpans] = Field(default_factory=list, alias="resourceSpans")

    def trace_ids(self) -> list[str]:
        """The id of every trace, in order of appearance."""
        spans = (span for group in self.resource_spans for scope in group.scope_spans for span in scope.spans)
        return list(dict.fromkeys(span.trace_id for span in spans))

    def flatten(self, *, is_dropped: SpanTest | None = None) -> list[Span]:
        """Every span, with the service taken from its resource.

        Attributes are most of the data, and converting them most of the work, so spans for which
        `is_dropped(name, attributes)` holds are left out before that.
        """
        spans: list[Span] = []
        for group in self.resource_spans:
            resource = _attributes(group.resource.attributes)
            service = str(resource.get(SERVICE_ATTRIBUTE) or UNKNOWN_SERVICE)
            for span in (span for scope in group.scope_spans for span in scope.spans):
                if is_dropped is None or not is_dropped(span.name, partial(_attribute, span.attributes)):
                    spans.append(_to_span(service, span))
        return spans


def _to_span(service: str, span: _Span) -> Span:
    return Span(
        trace_id=span.trace_id,
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        service=service,
        operation=span.name,
        start=from_unix_ns(span.start_ns),
        duration_ms=max(span.end_ns - span.start_ns, 0) / NS_PER_MS,
        error=span.status.code in _ERROR_CODES,
        attributes=_attributes(span.attributes),
    )


def _attributes(pairs: Iterable[_KeyValue]) -> dict[str, Any]:
    return {pair["key"]: _plain(pair.get("value", {})) for pair in pairs}


def _attribute(pairs: Iterable[_KeyValue], key: str) -> Any:  # the attribute decides the type
    return next((_plain(pair.get("value", {})) for pair in pairs if pair["key"] == key), None)


def _plain(value: Mapping[str, Any]) -> Any:  # the kind decides the type
    """The Python value of an OTLP value; None for an empty or unknown one."""
    raw: Any
    kind, raw = next(iter(value.items()), ("", None))
    if kind == "intValue":
        return int(raw)  # 64-bit integers arrive as strings
    if kind == "arrayValue":
        return [_plain(item) for item in raw.get("values", [])]
    if kind == "kvlistValue":
        return _attributes(raw.get("values", []))
    return raw if kind in _SCALARS else None

"""Flatten OTLP JSON trace data into telemetry spans."""

import base64
import binascii
import string
from typing import Annotated, Any, Final

from pydantic import AfterValidator, BaseModel, Field

from copilot.engine.telemetry.models import Span
from copilot.engine.telemetry.sources.timestamps import UnixNs, from_unix_ns

NS_PER_MS: Final = 1_000_000
SERVICE_ATTRIBUTE: Final = "service.name"
UNKNOWN_SERVICE: Final = "unknown_service"  # the OpenTelemetry default when a resource has no name
_ERROR_CODES: Final = frozenset({2, "2", "STATUS_CODE_ERROR"})
_TRACE_ID_BYTES: Final = 16
_SPAN_ID_BYTES: Final = 8
_HEX_DIGITS: Final = frozenset(string.hexdigits)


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


class _AnyValue(BaseModel):
    """An OTLP value: exactly one of the fields is set."""

    string_value: str | None = Field(default=None, alias="stringValue")
    bool_value: bool | None = Field(default=None, alias="boolValue")
    int_value: int | None = Field(default=None, alias="intValue")  # 64-bit integers arrive as strings
    double_value: float | None = Field(default=None, alias="doubleValue")
    bytes_value: str | None = Field(default=None, alias="bytesValue")
    array_value: "_ArrayValue | None" = Field(default=None, alias="arrayValue")
    kvlist_value: "_KeyValueList | None" = Field(default=None, alias="kvlistValue")

    def plain(self) -> Any:  # the attribute decides the type
        """The Python value."""
        if self.array_value is not None:
            return [item.plain() for item in self.array_value.values]
        if self.kvlist_value is not None:
            return _attributes(self.kvlist_value.values)
        scalars = (self.string_value, self.bool_value, self.int_value, self.double_value, self.bytes_value)
        return next((value for value in scalars if value is not None), None)


class _KeyValue(BaseModel):
    key: str
    value: _AnyValue = Field(default_factory=_AnyValue)


class _ArrayValue(BaseModel):
    values: list[_AnyValue] = Field(default_factory=list)


class _KeyValueList(BaseModel):
    values: list[_KeyValue] = Field(default_factory=list)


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

    def flatten(self) -> list[Span]:
        """Every span, with the service taken from its resource."""
        spans: list[Span] = []
        for group in self.resource_spans:
            resource = _attributes(group.resource.attributes)
            service = str(resource.get(SERVICE_ATTRIBUTE) or UNKNOWN_SERVICE)
            spans.extend(_to_span(service, span) for scope in group.scope_spans for span in scope.spans)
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


def _attributes(pairs: list[_KeyValue]) -> dict[str, Any]:
    return {pair.key: pair.value.plain() for pair in pairs}

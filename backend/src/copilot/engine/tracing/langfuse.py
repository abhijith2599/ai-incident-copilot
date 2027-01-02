"""Sends a `RunTrace` to Langfuse as OpenTelemetry spans over HTTP (OTLP, JSON)."""

import asyncio
import hashlib
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any, Final

import httpx
from pydantic import SecretStr

from copilot.core.logging import get_logger
from copilot.engine.agent.contracts import REPORTED
from copilot.engine.tracing.run_trace import ModelCall, RunTrace

PATH: Final = "/api/public/otel/v1/traces"
SEND_SECONDS: Final = 5.0
NAME: Final = "incident-run"
_OK, _ERROR = 1, 2  # status codes of OpenTelemetry
_INTERNAL: Final = 1  # the kind of every span
log = get_logger(__name__)

# Any: JSON.
type _Json = dict[str, Any]
type _Values = Mapping[str, str | int | None]


class LangfuseSink:
    """One per process. A trace that cannot be sent is lost and noted, and nothing waits for it."""

    def __init__(
        self, client: httpx.AsyncClient, host: str, public_key: SecretStr, secret_key: SecretStr
    ) -> None:
        """`client` is closed by the caller."""
        self._client, self._url = client, host.rstrip("/") + PATH
        self._auth = httpx.BasicAuth(public_key.get_secret_value(), secret_key.get_secret_value())

    async def send(self, trace: RunTrace) -> bool:
        """Whether Langfuse took it. Never raises for the network or the answer."""
        try:
            async with asyncio.timeout(SEND_SECONDS):  # in all; the limits of httpx count for each read
                answer = await self._client.post(
                    self._url, json=payload(trace), auth=self._auth, follow_redirects=False
                )
        except (httpx.HTTPError, TimeoutError) as error:
            log.warning("trace_not_sent", error=type(error).__name__)
            return False
        if not answer.is_success:
            log.warning("trace_not_sent", status=answer.status_code)
        return answer.is_success


def payload(trace: RunTrace) -> _Json:
    """The request body. The trace has the id of the run, so the two can be matched by hand."""
    resource = {"attributes": _attributes({"service.name": "incident-copilot"})}
    scope = {"scope": {"name": "copilot"}, "spans": list(_spans(trace))}
    return {"resourceSpans": [{"resource": resource, "scopeSpans": [scope]}]}


def _spans(trace: RunTrace) -> Iterator[_Json]:
    shared: _Values = {"langfuse.trace.name": NAME, "session.id": str(trace.incident_id)}
    about = {"status": trace.status.value, "stop_code": trace.stop_code}
    root = _span(trace, NAME, trace.started_at, trace.ended_at, {**shared, **_metadata(about)})
    code = _OK if trace.status in REPORTED else _ERROR
    yield root | {"status": {"code": code}}
    first_call = min((call.started_at for call in trace.calls), default=trace.ended_at)
    tools = {f"tool.{tool.value}": count for tool, count in trace.tools.items()}
    evidence = _span(trace, "evidence", trace.started_at, first_call, {**shared, **_metadata(tools)})
    yield evidence | {"parentSpanId": root["spanId"]}
    for call in trace.calls:
        yield _call_span(trace, call, shared) | {"parentSpanId": root["spanId"]}


def _call_span(trace: RunTrace, call: ModelCall, shared: _Values) -> _Json:
    used: _Values = {
        "langfuse.observation.type": "generation",
        "gen_ai.request.model": call.model,
        "gen_ai.usage.input_tokens": call.input_tokens,
        "gen_ai.usage.output_tokens": call.output_tokens,
    }
    return _span(trace, f"{call.node}-{call.seq}", call.started_at, call.ended_at, {**shared, **used})


def _span(trace: RunTrace, name: str, start: datetime, end: datetime, values: _Values) -> _Json:
    return {
        "traceId": trace.run_id.hex,
        "spanId": hashlib.sha256(f"{trace.run_id}:{name}".encode()).hexdigest()[:16],
        "name": name,
        "kind": _INTERNAL,
        "startTimeUnixNano": _nanos(start),
        "endTimeUnixNano": _nanos(max(start, end)),
        "attributes": _attributes(values),
    }


def _metadata(values: _Values) -> _Values:
    return {f"langfuse.observation.metadata.{name}": value for name, value in values.items()}


def _attributes(values: _Values) -> list[_Json]:
    return [
        {"key": key, "value": {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}}
        for key, value in values.items()
        if value is not None
    ]


def _nanos(moment: datetime) -> str:
    return str(round(moment.timestamp() * 1_000_000) * 1000)

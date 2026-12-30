"""Sends one request to one provider, once."""

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any, Final

import httpx
from pydantic import SecretStr

from copilot.engine.llm_gateway.contracts import ChatRequest, ChatResponse
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind, sort_failure
from copilot.engine.llm_gateway.registry import ModelSpec, Provider
from copilot.engine.llm_gateway.wire import payload, read_answer

_CONNECT_TIMEOUT_S: Final = 10.0
_MS_PER_SECOND: Final = 1000


class HttpSender:
    """The only part that knows the keys. Failures are returned, never raised.

    An exception of the HTTP library holds the request, and the request the key. Even `raise ... from None`
    keeps it as `__context__`, where an error reporter finds it, so none leaves this class.
    """

    def __init__(self, keys: Mapping[Provider, SecretStr]) -> None:
        """Use `keys`; a provider without a usable one is never called."""
        self._keys = {provider: key for provider, key in keys.items() if _is_usable(key)}
        # A redirect would carry the prompt elsewhere, and so would a proxy from the environment.
        self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False)

    async def close(self) -> None:
        """Close every connection."""
        await self._client.aclose()

    def has_key(self, provider: Provider) -> bool:
        """Whether this provider can be called."""
        return provider in self._keys

    async def send(
        self, spec: ModelSpec, request: ChatRequest, *, timeout_s: float
    ) -> ChatResponse | CallFailure:
        """One attempt, which ends after `timeout_s` at the latest."""
        # Escaped to ASCII: half a surrogate pair, which a model can produce, has no UTF-8 form.
        content = json.dumps(payload(spec, request)).encode("ascii")
        started = time.perf_counter()
        try:
            # The library's own timeouts count from byte to byte, so a trickle would never end.
            async with asyncio.timeout(timeout_s):
                response = await self._client.post(
                    spec.provider.chat_completions_url,
                    content=content,
                    headers=self._headers(spec.provider),
                    timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, _CONNECT_TIMEOUT_S)),
                )
        except (TimeoutError, httpx.TimeoutException):
            return CallFailure(FailureKind.TIMEOUT)
        except httpx.HTTPError:
            return CallFailure(FailureKind.UNREACHABLE)
        latency_ms = round((time.perf_counter() - started) * _MS_PER_SECOND)
        return _outcome(spec, response, latency_ms)

    def _headers(self, provider: Provider) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._keys[provider].get_secret_value()}",
            "Content-Type": "application/json",
        }


def _is_usable(key: SecretStr) -> bool:
    # The library quotes an illegal header value in its error, and that value is the key.
    value = key.get_secret_value()
    return bool(value) and value.isascii() and value.isprintable() and " " not in value


def _outcome(spec: ModelSpec, response: httpx.Response, latency_ms: int) -> ChatResponse | CallFailure:
    body = _json(response)
    if not response.is_success:
        return sort_failure(response.status_code, response.headers, body)
    answer = read_answer(body)
    if answer is None:
        return CallFailure(FailureKind.UNREADABLE, response.status_code)
    return ChatResponse(model=spec.name, latency_ms=latency_ms, **answer._asdict())


def _json(response: httpx.Response) -> Any:  # Any: JSON of a foreign service
    try:
        return response.json()
    except (ValueError, RecursionError):
        return None

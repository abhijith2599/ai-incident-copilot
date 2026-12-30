"""A `RoutedChat` on stand-ins, and the outcomes to give it."""

from collections.abc import Iterable
from typing import Any

import pytest

from copilot.engine.llm_gateway.contracts import (
    ChatResponse,
    Route,
)
from copilot.engine.llm_gateway.errors import LlmDeferredError
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind
from copilot.engine.llm_gateway.registry import Provider, Registry
from copilot.engine.llm_gateway.routed import RoutedChat, RunCaps
from tests.unit.engine.llm_gateway.gateway_parts import (
    ALL_PROVIDERS,
    FakeClock,
    MemoryQuotas,
    ScriptedSender,
    registry,
)
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response

PINNED = Route(tier="strong", models=("model-a",), pinned=True)
ANSWER = chat_response()
OVERLOADED = CallFailure(FailureKind.OVERLOADED, 503)
TIMEOUT = CallFailure(FailureKind.TIMEOUT)
REFUSED = CallFailure(FailureKind.REFUSED, 401)


def limit(kind: str, wait_s: float | None = None) -> CallFailure:
    return CallFailure(FailureKind(kind), 429, wait_s)


class Setup:
    def __init__(
        self,
        *outcomes: ChatResponse | CallFailure,
        models: Registry | None = None,
        takes_s: float = 0,
        keys: Iterable[Provider] = ALL_PROVIDERS,
        caps: RunCaps | None = None,
    ) -> None:
        self.clock = FakeClock()
        self.sender = ScriptedSender(*outcomes, clock=self.clock, takes_s=takes_s, keys=keys)
        self.quotas = MemoryQuotas(self.clock)
        self.chat = RoutedChat(models or registry(), self.sender, self.quotas, caps=caps, clock=self.clock)

    async def ask(self, **changes: Any) -> ChatResponse:
        return await self.chat.complete(KEY, chat_request(**changes))

    async def stop(self, **changes: Any) -> LlmDeferredError:
        with pytest.raises(LlmDeferredError) as caught:
            await self.ask(**changes)
        return caught.value

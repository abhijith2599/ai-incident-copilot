"""Records what a model answered."""

from copilot.engine.llm_gateway.contracts import CallKey, ChatClient, ChatRequest, ChatResponse
from copilot.engine.llm_gateway.registry import Registry
from copilot.engine.recorder.contracts import RecordedCall, RecordingStore


class RecordingChat:
    """A `ChatClient` that saves every answer of `inner` before returning it."""

    def __init__(self, inner: ChatClient, store: RecordingStore, registry: Registry) -> None:
        """Ask `inner`, save to `store`, take the settings of the answering model from `registry`."""
        self._inner = inner
        self._store = store
        self._registry = registry

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        """See `ChatClient.complete`. Errors of `inner` pass unrecorded."""
        response = await self._inner.complete(key, request)
        settings = self._registry.model(response.model).settings
        await self._store.save(RecordedCall.of(key, request, response, settings))
        return response

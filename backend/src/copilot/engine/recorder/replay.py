"""Answers from a recording instead of a model."""

from collections.abc import Sequence

from copilot.common.text import plain_text
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.registry import Registry
from copilot.engine.recorder.contracts import RecordedCall
from copilot.engine.recorder.differences import first_difference
from copilot.engine.recorder.errors import differs, stale
from copilot.engine.recorder.messages import RecorderMessages


class ReplayChat:
    """A `ReplayClient` for the calls of one run."""

    def __init__(self, calls: Sequence[RecordedCall], registry: Registry) -> None:
        """Hold `calls`.

        Raises:
            StaleRecordingError: A call is there twice or of another run, or `registry` has other settings
                for a recorded model or another pinned model.
        """
        self._calls = {call.key.seq: call for call in calls}
        self._used: set[int] = set()
        if len(self._calls) != len(calls) or len({call.key.run_id for call in calls}) > 1:
            raise stale(RecorderMessages.NOT_ONE_RUN)
        for call in calls:
            _check_settings(call, registry)
            _check_pinned_model(call.request.route, registry)

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        """See `ChatClient.complete`."""
        call = self._calls.get(key.seq)
        if key.seq in self._used:
            raise stale(RecorderMessages.ASKED_TWICE.format(call=_name(key)))
        if call is None or call.key.node != key.node:
            raise differs(RecorderMessages.NO_ANSWER.format(call=_name(key)))
        if call.request_sha256 != request.sha256():
            difference = first_difference(call.request, request)
            raise differs(RecorderMessages.OTHER_REQUEST.format(call=_name(key), difference=difference))
        self._used.add(key.seq)
        return call.response

    def check_all_used(self) -> None:
        """See `ReplayClient.check_all_used`."""
        unused = [_name(call.key) for seq, call in sorted(self._calls.items()) if seq not in self._used]
        if unused:
            raise differs(RecorderMessages.UNUSED.format(calls=", ".join(unused)))


def _check_settings(call: RecordedCall, registry: Registry) -> None:
    try:
        settings = registry.model(call.response.model).settings
    except KeyError:
        settings = None
    if settings != call.model_settings:
        model = plain_text(call.response.model)[:64]
        raise differs(RecorderMessages.OTHER_SETTINGS.format(model=model))


def _check_pinned_model(route: Route, registry: Registry) -> None:
    """A pinned recording stands for the model that a pinned run would ask today.

    One with failover does not: any model of its list may have answered, so a changed list proves nothing.
    """
    if not route.pinned:
        return
    try:
        now = registry.route(route.tier, pinned=True)
    except KeyError:
        now = None
    if now != route:
        model = plain_text(route.models[0])[:64]
        raise differs(RecorderMessages.OTHER_ROUTE.format(model=model, tier=route.tier))


def _name(key: CallKey) -> str:
    return f"{key.node} call {key.seq}"

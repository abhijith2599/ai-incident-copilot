"""A small request and answer to vary in tests."""

from typing import Any
from uuid import UUID

from copilot.engine.llm_gateway.contracts import CallKey, ChatMessage, ChatRequest, ChatResponse, Route

RUN_ID = UUID("00000000-0000-4000-8000-000000000001")
KEY = CallKey(run_id=RUN_ID, node="diagnose", seq=1)


def chat_request(**changes: Any) -> ChatRequest:
    values: dict[str, Any] = {
        "route": Route(tier="strong", models=("model-a", "model-b")),
        "messages": (ChatMessage(role="user", content="Why?"),),
        "schema_name": "diagnosis",
        "json_schema": {"type": "object"},
        "max_output_tokens": 100,
        "temperature": 0,
    }
    return ChatRequest(**(values | changes))


def chat_response(**changes: Any) -> ChatResponse:
    values: dict[str, Any] = {
        "text": "{}",
        "model": "model-a",
        "served_model": "vendor/model-a",
        "finish_reason": "stop",
        "input_tokens": 10,
        "output_tokens": 5,
        "latency_ms": 7,
    }
    return ChatResponse(**(values | changes))

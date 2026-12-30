"""The made-up registry that knows the models of the test answers."""

from typing import Any

from copilot.engine.llm_gateway.registry import Registry


def registry(*route: str, **changes: Any) -> Registry:
    """`route` replaces the models of the strong route, `changes` the settings of model-a."""
    spec: dict[str, Any] = {
        "name": "model-a",
        "provider": "groq",
        "model_id": "vendor/model-a",
        "tier": "strong",
        "limits": {"reset_tz": "UTC"},
        "max_input_tokens_per_call": 30_000,
        "max_output_tokens": 4_000,
        "json_schema": True,
        "tools": True,
    }
    other = spec | {"name": "model-z"}
    named = spec | changes
    routes = {"strong": list(route) or [named["name"], "model-z"]}
    return Registry.model_validate({"models": [named, other], "routes": routes})

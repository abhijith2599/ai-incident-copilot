from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from copilot.core.config import Settings
from copilot.engine.llm_gateway.registry import (
    GOOGLE_RESET_TZ,
    Limits,
    ModelSpec,
    Provider,
    Registry,
    load_registry,
)

BACKEND_ROOT = Path(__file__).resolve().parents[4]


def spec(**overrides: Any) -> ModelSpec:
    values: dict[str, Any] = {
        "name": "groq-strong",
        "provider": "groq",
        "model_id": "openai/gpt-oss-120b",
        "tier": "strong",
        "limits": {"reset_tz": "UTC"},
        "max_input_tokens_per_call": 5500,
        "max_output_tokens": 1500,
        "json_schema": True,
        "tools": True,
        **overrides,
    }
    return ModelSpec.model_validate(values)


def test_provider_endpoints_and_key_names() -> None:
    assert Provider.GEMINI.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert Provider.GROQ.base_url == "https://api.groq.com/openai/v1"
    assert Provider.NIM.base_url == "https://integrate.api.nvidia.com/v1"
    assert Provider.OPENROUTER.base_url == "https://openrouter.ai/api/v1"
    assert [p.key_env for p in Provider] == [
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "OPENROUTER_API_KEY",
    ]


@pytest.mark.parametrize("provider", list(Provider))
def test_chat_url_has_single_slashes(provider: Provider) -> None:
    url = provider.chat_completions_url
    assert url.endswith("/chat/completions")
    assert "//chat" not in url


@pytest.mark.parametrize("provider", list(Provider))
def test_every_provider_key_resolves_through_settings(provider: Provider) -> None:
    assert Settings().api_key(provider.key_env) is None


@pytest.mark.parametrize(
    ("overrides", "typo"),
    [({"limits": {"reset_tz": "UTC", "tmp": 100}}, "tmp"), ({"entitle": False}, "entitle")],
)
def test_unknown_keys_are_rejected(overrides: dict[str, Any], typo: str) -> None:
    with pytest.raises(ValidationError, match=typo):
        spec(**overrides)


def test_loads_yaml_and_selects_by_tier(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        """
models:
  - name: fast-one
    provider: groq
    model_id: openai/gpt-oss-20b
    tier: fast
    limits: {reset_tz: UTC}
    max_input_tokens_per_call: 5500
    max_output_tokens: 1500
    json_schema: true
    tools: true
  - name: strong-one
    provider: gemini
    model_id: gemini-x
    tier: strong
    limits: {reset_tz: America/Los_Angeles}
    max_input_tokens_per_call: 30000
    max_output_tokens: 4000
    json_schema: true
    tools: true
""",
        encoding="utf-8",
    )
    registry = load_registry(path)
    assert [m.name for m in registry.models] == ["fast-one", "strong-one"]
    assert [m.name for m in registry.for_tier("strong")] == ["strong-one"]


def test_call_budget_must_fit_tpm() -> None:
    with pytest.raises(ValidationError, match="exceeds tpm"):
        spec(
            limits={"tpm": 8000, "reset_tz": "UTC", "verified_on": date(2026, 12, 20), "source": "console"},
            max_input_tokens_per_call=7000,
            max_output_tokens=1500,
        )


def test_not_entitled_models_are_excluded() -> None:
    registry = Registry(
        models=[spec(name="a", entitled=False), spec(name="b", entitled=None), spec(name="c")]
    )
    assert [m.name for m in registry.for_tier("strong")] == ["b", "c"]


def test_limit_values_need_a_date_and_source() -> None:
    with pytest.raises(ValidationError, match="verified_on and source"):
        Limits(rpd=500, reset_tz="UTC")


def test_unknown_time_zone_is_rejected() -> None:
    with pytest.raises(ValidationError, match="time zone"):
        Limits(reset_tz="Mars/Olympus")


def test_google_models_reset_at_pacific_midnight() -> None:
    with pytest.raises(ValidationError, match=GOOGLE_RESET_TZ):
        spec(provider="gemini", model_id="gemini-x", limits={"reset_tz": "UTC"})


def test_duplicate_names_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate model name"):
        Registry(models=[spec(name="same"), spec(name="same")])


def test_shipped_models_yaml_is_valid() -> None:
    registry = load_registry(BACKEND_ROOT / "config" / "models.yaml")
    assert {m.provider for m in registry.models} == set(Provider)
    assert all(registry.for_tier(tier) for tier in ("fast", "strong", "classifier"))

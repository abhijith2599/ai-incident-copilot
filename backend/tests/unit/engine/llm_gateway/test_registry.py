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


def test_route_keeps_its_own_order_and_skips_unavailable_models() -> None:
    models = [spec(name="a"), spec(name="b", entitled=False), spec(name="c")]
    registry = Registry(models=models, routes={"strong": ["c", "b", "a"]})

    assert registry.route("strong").models == ("c", "a")
    assert registry.route("strong", pinned=True).models == ("c",)


def test_a_pinned_run_never_moves_to_the_next_model() -> None:
    models = [spec(name="a", entitled=False), spec(name="b")]
    registry = Registry(models=models, routes={"strong": ["a", "b"]})

    assert registry.route("strong").models == ("b",)
    with pytest.raises(KeyError, match="pinned"):
        registry.route("strong", pinned=True)


def test_a_tier_without_a_route_is_an_error() -> None:
    with pytest.raises(KeyError, match="no usable route"):
        Registry(models=[spec()]).route("strong")


@pytest.mark.parametrize(
    ("overrides", "route"),
    [
        ({}, []),
        ({}, ["groq-strong", "groq-strong"]),
        ({}, ["missing"]),
        ({"tier": "fast"}, ["groq-strong"]),
        ({"json_schema": False}, ["groq-strong"]),
    ],
)
def test_a_route_that_cannot_work_is_rejected(overrides: dict[str, Any], route: list[str]) -> None:
    with pytest.raises(ValidationError, match="route 'strong'"):
        Registry(models=[spec(**overrides)], routes={"strong": route})


def test_quota_names_the_account_and_the_providers_model() -> None:
    registry = Registry(models=[spec()], accounts={Provider.GROQ: "groq-main"})

    quota = registry.quota("groq-strong")

    assert (quota.account, quota.model_id) == ("groq-main", "openai/gpt-oss-120b")
    with pytest.raises(KeyError, match="no account label"):
        Registry(models=[spec()]).quota("groq-strong")


@pytest.mark.parametrize("label", ["AIzaSyExample", "someone@example.com", "a" * 33, ""])
def test_an_account_label_cannot_hold_a_key_or_an_address(label: str) -> None:
    with pytest.raises(ValidationError, match="accounts"):
        Registry(models=[spec()], accounts={Provider.GROQ: label})


def test_limits_are_known_with_requests_per_minute_and_day() -> None:
    dated = {"reset_tz": "UTC", "verified_on": date(2026, 12, 20), "source": "docs"}

    assert Limits.model_validate({"rpm": 10, "rpd": 100, **dated}).are_known
    assert not Limits.model_validate({"rpm": 10, **dated}).are_known
    assert not Limits(reset_tz="UTC").are_known


def test_settings_hold_the_reasoning_effort() -> None:
    assert spec(reasoning_effort="low").settings.reasoning_effort == "low"
    assert spec().settings.reasoning_effort is None
    with pytest.raises(ValidationError, match="reasoning_effort"):
        spec(reasoning_effort="extreme")


def test_shipped_models_yaml_is_valid() -> None:
    registry = load_registry(BACKEND_ROOT / "config" / "models.yaml")
    assert {m.provider for m in registry.models} == set(Provider)
    assert all(registry.for_tier(tier) for tier in ("fast", "strong", "classifier"))
    assert registry.route("strong").models == ("gemini-flash-lite-strong", "groq-gpt-oss-120b")
    assert all(registry.quota(name).limits.are_known for name in registry.route("strong").models)
    assert set(registry.accounts) == set(Provider)

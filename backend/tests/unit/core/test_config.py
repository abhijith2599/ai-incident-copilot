from pathlib import Path

import pytest
from pydantic import ValidationError

from copilot.core.config import RunMode, Settings, get_settings

DATABASE_URL = "postgresql+asyncpg://copilot:copilot@localhost:5432/copilot"
REDIS_URL = "redis://localhost:6379/0"


@pytest.fixture(autouse=True)
def required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    for name in ("MODE", "ALLOW_LIVE_LLM", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()


def load() -> Settings:
    return Settings(_env_file=None)


def test_defaults_to_snapshot_mode() -> None:
    assert load().mode is RunMode.SNAPSHOT


def test_run_modes_are_exactly_the_four_documented() -> None:
    assert {mode.value for mode in RunMode} == {"live", "snapshot", "replay", "demo"}


@pytest.mark.parametrize("mode", ["demo", "replay"])
def test_offline_modes_forbid_live_llm(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("ALLOW_LIVE_LLM", "true")
    with pytest.raises(ValidationError, match=f"{mode} mode cannot call live LLMs"):
        load()


@pytest.mark.parametrize("mode", ["demo", "replay"])
def test_offline_modes_load_with_live_llm_off(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("ALLOW_LIVE_LLM", "false")
    assert load().mode == mode


def test_unknown_mode_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODE", "production")
    with pytest.raises(ValidationError):
        load()


def test_missing_database_url_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(ValidationError, match="database_url"):
        load()


def test_api_keys_never_appear_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "abc-secret")
    settings = load()
    assert "abc-secret" not in repr(settings)
    assert settings.groq_api_key is not None
    assert settings.groq_api_key.get_secret_value() == "abc-secret"


def test_missing_api_key_is_none() -> None:
    assert load().gemini_api_key is None


def test_empty_env_values_fall_back_to_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    settings = load()
    assert settings.mode is RunMode.SNAPSHOT
    assert settings.gemini_api_key is None


def test_models_file_defaults_to_backend_config() -> None:
    assert load().models_file == Path("config/models.yaml")


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()

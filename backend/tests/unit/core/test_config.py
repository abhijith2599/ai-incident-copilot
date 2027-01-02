from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import HttpUrl, ValidationError

from copilot.core.config import (
    BACKEND_ROOT,
    LOCAL_DATABASE_URL,
    RunMode,
    Settings,
    get_settings,
    offline_settings,
)
from copilot.core.database_logins import database_url
from copilot.core.paths import main_checkout


def load() -> Settings:
    return Settings()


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


def test_infrastructure_urls_default_to_local_services() -> None:
    assert str(load().database_url) == LOCAL_DATABASE_URL


def test_the_owner_uses_the_password_of_the_set_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = uuid4().hex
    (tmp_path / "copilot.password").write_text(f"{kept}\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_LOGIN_DIR", str(tmp_path))

    assert f"copilot:{kept}@127.0.0.1:5433/" in str(load().database_url)
    assert str(offline_settings().database_url) == LOCAL_DATABASE_URL

    own = database_url("other", uuid4().hex, "db:5432")
    monkeypatch.setenv("DATABASE_URL", own)
    assert str(load().database_url) == own


def test_the_passwords_of_a_laptop_lie_beside_its_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_LOGIN_DIR")
    folder = load().database_login_dir

    assert folder == main_checkout(BACKEND_ROOT.parent) / "data" / "database-logins"


def test_invalid_database_url_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "not-a-url")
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
    assert load().models_file == BACKEND_ROOT / "config" / "models.yaml"


def test_api_key_lookup_by_env_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", "nv-secret")
    key = load().api_key("NVIDIA_API_KEY")
    assert key is not None
    assert key.get_secret_value() == "nv-secret"
    assert load().api_key("GROQ_API_KEY") is None


@pytest.mark.parametrize("name", ["DATABASE_URL", "UNKNOWN_API_KEY"])
def test_api_key_lookup_rejects_other_settings(name: str) -> None:
    with pytest.raises(KeyError):
        load().api_key(name)


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()


@pytest.mark.parametrize("name", ["prometheus_url", "loki_url", "jaeger_url", "alertmanager_url"])
def test_telemetry_urls_default_to_ipv4_loopback(name: str) -> None:
    assert getattr(load(), name).host == "127.0.0.1"


def test_telemetry_url_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOKI_URL", "http://loki:3100")
    assert str(load().loki_url) == "http://loki:3100/"


def test_telemetry_paths_default_inside_the_repo() -> None:
    settings = load()
    assert settings.metric_queries_file == BACKEND_ROOT / "config" / "telemetry" / "metrics.yaml"
    assert settings.deploy_repo == main_checkout(BACKEND_ROOT.parent) / "data" / "shoplite-deploy-repo"
    assert settings.snapshot_dir == BACKEND_ROOT / "snapshots"


def test_the_langfuse_key_is_never_sent_in_clear() -> None:
    with pytest.raises(ValidationError, match="https"):
        Settings(langfuse_host=HttpUrl("http://langfuse.example"))

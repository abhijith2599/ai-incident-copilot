"""The host and origin names that the api accepts."""

import pytest

from copilot.core.config import Settings


def test_the_defaults_are_the_loopback_names_with_the_port() -> None:
    settings = Settings(api_port=8001)

    assert settings.api_allowed_hosts == ("127.0.0.1:8001", "localhost:8001")
    assert settings.api_allowed_origins == ("http://127.0.0.1:8001", "http://localhost:8001")


def test_the_environment_gives_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_ALLOWED_HOSTS", "api:8000, 127.0.0.1:8000")
    monkeypatch.setenv("API_ALLOWED_ORIGINS", "http://localhost:5173")

    settings = Settings()

    assert settings.api_allowed_hosts == ("api:8000", "127.0.0.1:8000")
    assert settings.api_allowed_origins == ("http://localhost:5173",)

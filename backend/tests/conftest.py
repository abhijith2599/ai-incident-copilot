"""Shared fixtures: every test runs with settings from defaults only, never the developer's env or .env."""

from collections.abc import Iterator

import pytest

from copilot.core.config import Settings, get_settings


@pytest.fixture(autouse=True)
def isolated_settings(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    # Only tests with a real database may need the owner's password of this laptop.
    if request.node.get_closest_marker("integration") is None:
        monkeypatch.setenv("DATABASE_LOGIN_DIR", str(tmp_path_factory.getbasetemp() / "no-logins"))
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()

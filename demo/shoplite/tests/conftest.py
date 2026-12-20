"""Shared fixtures: settings isolation and an in-memory cache."""

import pytest

from shoplite.common.settings import get_settings


@pytest.fixture(autouse=True)
def _clean_settings_cache() -> None:
    get_settings.cache_clear()


class FakeCache:
    """In-memory `KeyValue`."""

    def __init__(self, *, up: bool = True) -> None:
        self.data: dict[str, str] = {}
        self.up = up

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        self.data[key] = value

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        return self.data.setdefault(key, value) == value

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)

    async def ping(self) -> bool:
        return self.up

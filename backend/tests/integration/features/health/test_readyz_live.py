"""Readiness against the real compose services (`docker compose --profile core up -d --wait`)."""

import pytest

from copilot.core.config import get_settings
from copilot.features.health.service import check_db, check_redis

pytestmark = pytest.mark.integration


async def test_services_are_reachable() -> None:
    settings = get_settings()
    assert await check_db(str(settings.database_url)) is True
    assert await check_redis(str(settings.redis_url)) is True

"""The real check functions against unreachable servers: they return False quickly and never raise."""

from copilot.features.health.service import check_db, check_redis


async def test_check_db_false_when_unreachable() -> None:
    assert await check_db("postgresql+asyncpg://u:p@127.0.0.1:1/none") is False


async def test_check_redis_false_when_unreachable() -> None:
    assert await check_redis("redis://127.0.0.1:1/0") is False

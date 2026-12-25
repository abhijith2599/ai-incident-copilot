"""Shared window and HTTP client for the source tests."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from copilot.engine.telemetry.models import TimeWindow

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


@pytest.fixture
def window() -> TimeWindow:
    return TimeWindow(start=START, end=START + timedelta(hours=1))


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=1) as http_client:
        yield http_client

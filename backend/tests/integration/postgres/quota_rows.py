"""Rows of the quota table, placed at any time, for tests of the limits."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select

from copilot.core.db import Database
from copilot.engine.llm_gateway.models import QuotaRow
from copilot.engine.llm_gateway.registry import Limits, ModelQuota, Provider


def quota(model_id: str = "model-a", **limits: Any) -> ModelQuota:
    values = {"reset_tz": "UTC", "rpm": 100, "rpd": 1000, "verified_on": "2026-12-21", "source": "docs"}
    return ModelQuota(
        account="groq-main",
        provider=Provider.GROQ,
        model_id=model_id,
        limits=Limits.model_validate(values | limits),
    )


async def add_call(database: Database, *, age_s: float, tokens: int = 10, model_id: str = "model-a") -> None:
    values = {"account": "groq-main", "provider": "groq", "model_id": model_id, "kind": "call"}
    created_at = func.clock_timestamp() - timedelta(seconds=age_s)
    async with database.sessions.begin() as session:
        await session.execute(
            insert(QuotaRow).values(id=uuid4(), created_at=created_at, reserved_tokens=tokens, **values)
        )


async def counted_calls(database: Database) -> int:
    async with database.sessions() as session:
        statement = select(func.count()).select_from(QuotaRow).where(QuotaRow.kind == "call")
        return (await session.execute(statement)).scalar_one()

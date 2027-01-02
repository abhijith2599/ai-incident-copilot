"""The queries about tokens. The api may only read; the rest needs the login of the owner."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.features.access.models import ApiTokenRow


async def read_clock(session: AsyncSession) -> datetime:
    """The time of the database, which sets and judges every expiry."""
    now: datetime = (await session.scalars(select(func.clock_timestamp()))).one()
    return now


async def find_token(session: AsyncSession, sha256: str) -> ApiTokenRow | None:
    """The token with this hash, whatever its state."""
    return await session.get(ApiTokenRow, sha256)


async def has_unrevoked_name(session: AsyncSession, name: str) -> bool:
    """Whether a token of this name was not revoked, expired or not."""
    found = await session.scalar(
        select(ApiTokenRow.sha256).where(ApiTokenRow.name == name, ApiTokenRow.revoked_at.is_(None))
    )
    return found is not None


async def add_token(
    session: AsyncSession, *, sha256: str, name: str, role: str, lifetime: timedelta
) -> datetime:
    """Store a token and return when it expires."""
    statement = (
        insert(ApiTokenRow)
        .values(sha256=sha256, name=name, role=role, expires_at=func.clock_timestamp() + lifetime)
        .returning(ApiTokenRow.expires_at)
    )
    return (await session.scalars(statement)).one()


async def list_tokens(session: AsyncSession) -> Sequence[ApiTokenRow]:
    """Every token, the oldest first."""
    rows = await session.scalars(select(ApiTokenRow).order_by(ApiTokenRow.created_at))
    return rows.all()


async def revoke_name(session: AsyncSession, name: str) -> bool:
    """Revoke the token of this name. False if there is none to revoke."""
    statement = (
        update(ApiTokenRow)
        .where(ApiTokenRow.name == name, ApiTokenRow.revoked_at.is_(None))
        .values(revoked_at=func.clock_timestamp())
        .returning(ApiTokenRow.sha256)
    )
    return (await session.scalars(statement)).first() is not None

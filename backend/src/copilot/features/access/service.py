"""Make, check, list and revoke tokens. A token is shown once; only its hash is stored."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from copilot.features.access import repository
from copilot.features.access.constants import TOKEN_BYTES, TOKEN_PATTERN, TOKEN_PREFIX
from copilot.features.access.models import ApiTokenRow
from copilot.features.access.schemas import ApiRole, ApiToken


@dataclass(frozen=True, slots=True)
class NewToken:
    """What the command prints. `secret` exists only here."""

    secret: str
    expires_at: datetime


def token_sha256(secret: str) -> str:
    """The form in which a token is stored. It is random and long, so a plain hash is enough."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _token_of(row: ApiTokenRow) -> ApiToken:
    return ApiToken.model_validate(
        {name: getattr(row, name) for name in ApiToken.model_fields} | {"role": ApiRole(row.role)}
    )


async def authenticate(session: AsyncSession, secret: str) -> ApiToken | None:
    """The token that `secret` opens now; None for anything else, such as a token of the tool server."""
    if not TOKEN_PATTERN.fullmatch(secret):
        return None
    return await _valid(session, token_sha256(secret))


async def is_still_valid(session: AsyncSession, sha256: str) -> bool:
    """Whether a token that was accepted before has not been revoked or expired since."""
    return await _valid(session, sha256) is not None


async def _valid(session: AsyncSession, sha256: str) -> ApiToken | None:
    row = await repository.find_token(session, sha256)
    if row is None:
        return None
    token = _token_of(row)
    return token if token.is_valid(await repository.read_clock(session)) else None


async def create_token(session: AsyncSession, name: str, role: ApiRole, lifetime: timedelta) -> NewToken:
    """Make a token under a name that no other unrevoked one has.

    Raises:
        ValueError: The name is taken.
    """
    if await repository.has_unrevoked_name(session, name):
        raise ValueError(f"there is a token named {name} already; revoke it first")
    secret = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
    expires_at = await repository.add_token(
        session, sha256=token_sha256(secret), name=name, role=role.value, lifetime=lifetime
    )
    return NewToken(secret=secret, expires_at=expires_at)


async def list_tokens(session: AsyncSession) -> list[ApiToken]:
    """Every token, the oldest first."""
    return [_token_of(row) for row in await repository.list_tokens(session)]


async def revoke_token(session: AsyncSession, name: str) -> bool:
    """Revoke the token of this name; False if there is none."""
    return await repository.revoke_name(session, name)

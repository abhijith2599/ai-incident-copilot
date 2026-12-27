"""Checks bearer tokens. Whatever is wrong, the client gets the same 401 and the log gets no token."""

import time
from typing import Any, Final

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from mcp.server.auth.provider import AccessToken

from copilot.core.constants import REDACTED
from copilot.core.logging import get_logger
from copilot.engine.mcp_server.contracts import (
    JWT_ALGORITHM,
    JWT_AUDIENCE,
    JWT_ISSUER,
    MAX_JWT_LIFETIME,
    Caller,
)

MAX_TOKEN_CHARS: Final = 2048  # ours have about 400; parsing starts before the signature check
# Docker's clock drifts from the one that issued the token after the laptop slept.
CLOCK_DRIFT_S: Final = 10
_REQUIRED_CLAIMS: Final = ["iss", "aud", "iat", "exp", "sub", "role", "scope", "jti"]
log = get_logger(__name__)


class _LifetimeError(ValueError):
    """The token is valid for longer than we ever issue, or its times are not whole seconds."""


class JwtVerifier:
    """The SDK's `TokenVerifier` for our own Ed25519 tokens."""

    def __init__(self, public_key: Ed25519PublicKey) -> None:
        """Verify with `public_key` only; the header of a token never chooses the key or the algorithm."""
        self._public_key = public_key

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the verified claims, or None, which the SDK answers with 401."""
        if len(token) > MAX_TOKEN_CHARS:
            log.warning("mcp_credentials_refused", reason="TooLong")
            return None
        try:
            claims = self._claims(token)
            caller = Caller.from_claims(claims)
        # RecursionError: deeply nested JSON in the unverified header.
        except (jwt.PyJWTError, ValueError, OverflowError, RecursionError) as exc:
            log.warning("mcp_credentials_refused", reason=type(exc).__name__)
            return None
        return AccessToken(
            token=REDACTED,  # nothing needs it any more, and the repr of an AccessToken shows it
            client_id=caller.subject,
            scopes=[],
            expires_at=claims["exp"],
            subject=caller.subject,
            claims=claims,
        )

    def _claims(self, token: str) -> dict[str, Any]:  # JWT payload: arbitrary JSON until `Caller` checks it
        claims: dict[str, Any] = jwt.decode(
            token,
            self._public_key,
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            leeway=CLOCK_DRIFT_S,
            options={"require": _REQUIRED_CLAIMS, "strict_aud": True},
        )
        issued_at, expires_at = claims["iat"], claims["exp"]
        if type(issued_at) is not int or type(expires_at) is not int:
            raise _LifetimeError
        if expires_at <= time.time():  # the leeway is for a token that seems too new, not for an old one
            raise jwt.ExpiredSignatureError
        if expires_at - issued_at > MAX_JWT_LIFETIME.total_seconds():
            raise _LifetimeError
        return claims

"""Creates tokens. Used by the command line and by tests; the server itself never mints."""

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from copilot.engine.mcp_server.contracts import (
    JWT_ALGORITHM,
    JWT_AUDIENCE,
    JWT_ISSUER,
    MAX_JWT_LIFETIME,
    Caller,
)


def mint_token(key: Ed25519PrivateKey, caller: Caller, lifetime: timedelta) -> str:
    """Sign a token for `caller`; raise `ValueError` unless it lives between a second and an hour."""
    if not timedelta(seconds=1) <= lifetime <= MAX_JWT_LIFETIME:
        raise ValueError(f"the lifetime must be between 1 second and {MAX_JWT_LIFETIME}")
    issued_at = int(datetime.now(UTC).timestamp())
    claims: dict[str, Any] = {  # a JWT payload mixes strings and numbers
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": issued_at,
        "exp": issued_at + int(lifetime.total_seconds()),
        "sub": caller.subject,
        "role": caller.role.value,
        "scope": caller.scope,
        "jti": caller.jti,
    }
    if caller.run_id is not None:
        claims["run_id"] = str(caller.run_id)
    return jwt.encode(claims, key, algorithm=JWT_ALGORITHM)

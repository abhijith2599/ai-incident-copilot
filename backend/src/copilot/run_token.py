"""Mints the token of one agent run. The agent sees only its `TokenSource`, never a signing key."""

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Final
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.mcp_server.auth import mint_token
from copilot.engine.mcp_server.contracts import (
    MAX_JWT_LIFETIME,
    SNAPSHOT_PREFIX,
    Caller,
    Role,
    Scope,
)

# A token is replaced this long before its end, which covers a slow call and a clock that runs ahead.
RENEW_BEFORE: Final = timedelta(minutes=5)


class RunTokenSource:
    """A `TokenSource` for one run and one scope."""

    def __init__(
        self,
        key: Ed25519PrivateKey,
        run_id: UUID,
        scope: Scope,
        *,
        lifetime: timedelta = MAX_JWT_LIFETIME,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Sign with `key`; raise `ValueError` for a bad scope or a lifetime that no token may have.

        `clock` returns seconds since 1970, as the server's check of the expiry does.
        """
        if not timedelta(seconds=1) <= lifetime <= MAX_JWT_LIFETIME:
            raise ValueError("the lifetime must be between a second and an hour")
        self._key = key
        # One subject per run: the server's seats, slots and rate limit are counted for each subject.
        self._caller = Caller(
            subject=f"agent:{run_id}", role=Role.AGENT, scope=scope, jti=uuid4().hex, run_id=run_id
        )
        self._lifetime = lifetime
        self._use_for = lifetime - min(RENEW_BEFORE, lifetime / 3)
        self._clock = clock
        self._token = ""
        self._renew_at = 0.0

    @classmethod
    def throwaway(cls, run_id: UUID, scope: Scope) -> "RunTokenSource":
        """For replays: a new key pair in memory, so that no key file is read.

        The server of the replay has to be given `public_key`.

        Raises:
            ValueError: The scope is not a snapshot; a replay never reads live data.
        """
        if not scope.startswith(SNAPSHOT_PREFIX):
            raise ValueError("a throwaway key is only for a snapshot scope")
        return cls(Ed25519PrivateKey.generate(), run_id, scope)

    @property
    def public_key(self) -> Ed25519PublicKey:
        """The key a server needs to accept these tokens."""
        return self._key.public_key()

    @property
    def public_key_pem(self) -> bytes:
        """The same as the content of a key file."""
        return self.public_key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)

    def token(self, *, renew: bool = False) -> str:
        """The current token, minted again when it is nearly over or `renew` asks for it."""
        now = self._clock()
        if renew or now >= self._renew_at:
            caller = self._caller.model_copy(update={"jti": uuid4().hex})
            try:
                self._token = mint_token(self._key, caller, self._lifetime)
            except Exception:  # whatever the library raises may quote the key or the claims
                raise ToolAccessError from None
            self._renew_at = now + self._use_for.total_seconds()
        return self._token

    def __repr__(self) -> str:
        """Without the key and the token."""
        return f"RunTokenSource(subject={self._caller.subject!r}, scope={self._caller.scope!r})"

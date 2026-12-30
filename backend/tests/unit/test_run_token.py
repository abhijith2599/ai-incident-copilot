"""The token of one run: what it claims, how long it lives, and that it is never shown."""

from datetime import timedelta
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from copilot import run_token
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.mcp_server.auth import JwtVerifier
from copilot.run_token import RunTokenSource

RUN = UUID("5b0f8f6e-6c55-4a43-9c0e-6c1b6a2d9f10")
SCOPE = "snapshot:inc-20261201T100000Z-0a1b2c"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def claims(token: str) -> dict[str, object]:
    found: dict[str, object] = jwt.decode(token, options={"verify_signature": False})
    return found


async def test_the_server_accepts_the_token_of_a_replay_with_the_public_key_alone() -> None:
    source = RunTokenSource.throwaway(RUN, SCOPE)
    key = load_pem_public_key(source.public_key_pem)

    accepted = await JwtVerifier(key).verify_token(source.token())  # type: ignore[arg-type]  # Ed25519

    assert accepted is not None
    assert accepted.claims is not None
    assert (accepted.claims["sub"], accepted.claims["run_id"]) == (f"agent:{RUN}", str(RUN))
    assert (accepted.claims["role"], accepted.claims["scope"]) == ("agent", SCOPE)
    assert accepted.claims["exp"] - accepted.claims["iat"] <= 3600


def test_a_throwaway_key_reads_no_live_data() -> None:
    with pytest.raises(ValueError, match="snapshot"):
        RunTokenSource.throwaway(RUN, "live")


def test_two_replays_have_different_keys() -> None:
    one, other = RunTokenSource.throwaway(RUN, SCOPE), RunTokenSource.throwaway(RUN, SCOPE)

    assert one.public_key_pem != other.public_key_pem


def test_a_token_is_kept_until_shortly_before_its_end() -> None:
    clock = Clock()
    key = Ed25519PrivateKey.generate()
    source = RunTokenSource(key, RUN, SCOPE, lifetime=timedelta(minutes=30), clock=clock)
    first = source.token()
    clock.now += 25 * 60 - 1
    assert source.token() == first

    clock.now += 1
    second = source.token()
    assert second != first
    assert claims(second)["jti"] != claims(first)["jti"]


def test_renew_always_mints() -> None:
    source = RunTokenSource.throwaway(RUN, SCOPE)

    assert source.token(renew=True) != source.token(renew=True)


@pytest.mark.parametrize("lifetime", [timedelta(hours=1, seconds=1), timedelta(0)])
def test_a_lifetime_no_token_may_have_is_refused(lifetime: timedelta) -> None:
    key = Ed25519PrivateKey.generate()

    with pytest.raises(ValueError, match="lifetime"):
        RunTokenSource(key, RUN, SCOPE, lifetime=lifetime)


def test_a_scope_that_is_none_is_refused() -> None:
    with pytest.raises(ValueError, match="scope"):
        RunTokenSource.throwaway(RUN, "everything")


def test_the_token_and_the_key_are_in_no_repr() -> None:
    source = RunTokenSource.throwaway(RUN, SCOPE)
    token = source.token()

    for shown in (repr(source), str(source)):
        assert token not in shown
        assert "key" not in shown.lower()


def test_a_failure_to_mint_tells_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> str:
        raise RuntimeError("secret key material")

    monkeypatch.setattr(run_token, "mint_token", fail)

    with pytest.raises(ToolAccessError) as raised:
        RunTokenSource.throwaway(RUN, SCOPE).token()

    assert "secret" not in str(raised.value)
    assert raised.value.__suppress_context__  # or the traceback would print what failed

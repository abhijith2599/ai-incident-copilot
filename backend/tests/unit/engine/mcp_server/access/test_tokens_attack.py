"""Attack tests 1-3: whoever has no valid token of ours reaches nothing."""

import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from copilot.engine.mcp_server.auth.verifier import MAX_TOKEN_CHARS, JwtVerifier
from tests.unit.engine.mcp_server.access.harness import INCIDENT, KEY, LOGS, legacy, modern, serve

NOW = int(datetime.now(UTC).timestamp())
CLAIMS = {
    "iss": "incident-copilot",
    "aud": "incident-copilot-mcp",
    "iat": NOW,
    "exp": NOW + 600,
    "sub": "triage",
    "role": "agent",
    "scope": "live",
    "jti": "t1",
}


def signed(**changes: Any) -> str:
    claims = {key: value for key, value in {**CLAIMS, **changes}.items() if value is not None}
    return jwt.encode(claims, KEY, algorithm="EdDSA")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unsigned(algorithm: str) -> str:
    return f"{b64(json.dumps({'alg': algorithm, 'typ': 'JWT'}).encode())}.{b64(json.dumps(CLAIMS).encode())}."


def hs256_with_public_key(encoding: Encoding, form: PublicFormat) -> str:
    secret = KEY.public_key().public_bytes(encoding, form)
    head = unsigned("HS256").removesuffix(".")
    return f"{head}.{b64(hmac.new(secret, head.encode(), hashlib.sha256).digest())}"


def tampered() -> str:
    head, _, signature = signed(role="external").split(".")
    return f"{head}.{b64(json.dumps(CLAIMS).encode())}.{signature}"


FORGED: dict[str, Callable[[], str]] = {
    "no token": lambda: "",
    "not a jwt": lambda: "abc",
    "other key": lambda: jwt.encode(CLAIMS, Ed25519PrivateKey.generate(), algorithm="EdDSA"),
    "changed claims": tampered,
    "alg none": lambda: unsigned("none"),
    "alg None": lambda: unsigned("None"),
    "hs256 pem": lambda: hs256_with_public_key(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
    "hs256 raw": lambda: hs256_with_public_key(Encoding.Raw, PublicFormat.Raw),
    "nested header": lambda: f"{b64(b'[' * 1400)}.e30.",
    "too long": lambda: "a" * (MAX_TOKEN_CHARS + 1),
}
WRONG_CLAIMS: list[dict[str, Any]] = [
    {"iat": NOW - 700, "exp": NOW - 100},
    {"exp": NOW + 3601},
    {"iat": NOW + 1000, "exp": NOW + 1600},
    {"iat": float(NOW), "exp": NOW + 600},
    {"iss": "someone-else"},
    {"aud": "another-api"},
    {"aud": ["incident-copilot-mcp", "another-api"]},
    *({claim: None} for claim in CLAIMS),
    {"role": "admin"},
    {"role": ["agent"]},
    {"scope": "snapshot:../../evals"},
    {"scope": f"snapshot:{INCIDENT}\n"},
    {"scope": f"snapshot:{INCIDENT}/.."},
    {"scope": "live\n"},
    {"sub": "triage\n"},
    {"run_id": "not-a-uuid"},
]


async def assert_unauthorised(bearer: str) -> None:
    call = {"name": "log_errors", "arguments": LOGS}
    async with serve() as bench:
        for body, headers in (modern("tools/call", call), (legacy("tools/call", call), None)):
            response = await bench.post(body, headers, bearer=bearer)
            assert response.status_code == 401
            assert not bearer or bearer not in response.text
        assert (bench.ran, bench.audit.records) == ([], [])


@pytest.mark.parametrize("name", FORGED)
async def test_1_forged_token_is_refused(name: str) -> None:
    await assert_unauthorised(FORGED[name]())


@pytest.mark.parametrize("changes", WRONG_CLAIMS, ids=str)
async def test_2_and_3_wrong_claims_are_refused(changes: dict[str, Any]) -> None:
    await assert_unauthorised(signed(**changes))


async def test_clock_drift_is_forgiven_but_not_a_longer_life() -> None:
    now = int(datetime.now(UTC).timestamp())
    verifier = JwtVerifier(KEY.public_key())
    for claims, accepted in (
        ({"iat": now + 6, "nbf": now + 6, "exp": now + 3606}, True),
        ({"iat": now + 6, "exp": now + 3607}, False),
        ({"iat": now + 30, "exp": now + 600}, False),
        ({"nbf": now + 30}, False),
        ({"iat": now - 600, "exp": now - 2}, False),
    ):
        assert (await verifier.verify_token(signed(**claims)) is not None) is accepted, claims


async def test_valid_token_is_accepted_and_not_kept() -> None:
    token = signed(scope=f"snapshot:{INCIDENT}")
    verified = await JwtVerifier(KEY.public_key()).verify_token(token)
    assert verified is not None
    assert verified.claims is not None
    assert verified.claims["scope"] == f"snapshot:{INCIDENT}"
    assert token not in repr(verified)


async def test_22_refused_token_is_not_logged(written_logs: Callable[[], str]) -> None:
    token = signed(role="admin")
    assert await JwtVerifier(KEY.public_key()).verify_token(token) is None
    logged = written_logs()
    assert "mcp_credentials_refused" in logged
    assert not any(part in logged for part in token.split("."))

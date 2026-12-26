"""What the attack tests cannot reach: keys, limiter memory, and mistakes in setting up the server."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import mcp
import pytest
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from mcp import Client
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError

from copilot.engine.mcp_server.auth import JwtVerifier, ensure_key_pair, load_public_key, mint_token
from copilot.engine.mcp_server.contracts import DecisionCode, RateLimit, RateVerdict
from copilot.engine.mcp_server.errors import KeyFileError
from copilot.engine.mcp_server.log_guard import GUARDED_LOGGERS
from copilot.engine.mcp_server.messages import REFUSALS
from copilot.engine.mcp_server.middleware import AccessMiddleware
from copilot.engine.mcp_server.policy import RolePolicyEngine, SlidingWindowLimiter
from copilot.engine.mcp_server.tool_call import current_call
from tests.unit.engine.mcp_server.access.harness import KEY, MemoryAudit, caller, shipped_policy

NOT_SERVED = {
    "mcp.server.auth.handlers.authorize",
    "mcp.server.sse",
    "mcp.shared.direct_dispatcher",
}


def test_key_pair_is_created_once_and_verifies(tmp_path: Path) -> None:
    private, public = tmp_path / "keys" / "private.pem", tmp_path / "keys" / "public.pem"
    ensure_key_pair(private, public)
    first = private.read_bytes()
    public.unlink()
    ensure_key_pair(private, public)
    assert private.read_bytes() == first
    load_public_key(public)


def test_key_files_must_differ(tmp_path: Path) -> None:
    for public in (tmp_path / "key.pem", tmp_path / "x" / ".." / "key.pem"):
        with pytest.raises(KeyFileError, match="different"):
            ensure_key_pair(tmp_path / "key.pem", public)
    assert list(tmp_path.iterdir()) == []


def test_crash_while_writing_leaves_no_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(_: int) -> None:
        raise OSError("disk full")

    private, public = tmp_path / "private.pem", tmp_path / "public.pem"
    monkeypatch.setattr("os.fsync", crash)
    with pytest.raises(OSError, match="disk full"):
        ensure_key_pair(private, public)
    assert list(tmp_path.iterdir()) == []
    monkeypatch.undo()
    ensure_key_pair(private, public)


def test_commands_started_together_share_one_key(tmp_path: Path) -> None:
    private, public = tmp_path / "private.pem", tmp_path / "public.pem"
    with ThreadPoolExecutor(8) as pool:
        keys = list(pool.map(lambda _: ensure_key_pair(private, public).private_bytes_raw(), range(16)))
    assert set(keys) == {ensure_key_pair(private, public).private_bytes_raw()}
    assert {path.name for path in tmp_path.iterdir()} == {"private.pem", "public.pem"}


def test_server_refuses_other_keys(tmp_path: Path) -> None:
    ensure_key_pair(tmp_path / "private.pem", tmp_path / "public.pem")
    other = generate_private_key(SECP256R1())
    (tmp_path / "ec.pem").write_bytes(
        other.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    (tmp_path / "text.pem").write_text("no key", encoding="utf-8")
    for name in ("private.pem", "ec.pem", "text.pem", "missing.pem"):
        with pytest.raises(KeyFileError):
            load_public_key(tmp_path / name)


def test_minting_refuses_other_private_keys(tmp_path: Path) -> None:
    other = generate_private_key(SECP256R1())
    pem = other.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    for content in (pem, b"no key"):
        (tmp_path / "private.pem").write_bytes(content)
        with pytest.raises(KeyFileError):
            ensure_key_pair(tmp_path / "private.pem", tmp_path / "public.pem")


@pytest.mark.parametrize("lifetime", [timedelta(0), timedelta(seconds=-5), timedelta(hours=1, seconds=1)])
def test_only_short_tokens_are_minted(lifetime: timedelta) -> None:
    with pytest.raises(ValueError, match="lifetime"):
        mint_token(KEY, caller(), lifetime)


async def test_longest_token_is_accepted() -> None:
    token = mint_token(KEY, caller(), timedelta(hours=1))
    assert await JwtVerifier(KEY.public_key()).verify_token(token) is not None


def test_limiter_window_slides_and_is_kept_per_subject() -> None:
    now = [0.0]
    limiter, limit = SlidingWindowLimiter(lambda: now[0]), RateLimit(calls=2, per_seconds=10)
    first, second = caller(subject="a"), caller(subject="b")
    verdicts = []
    for at in (0, 5, 6, 7, 10, 11, 17):
        now[0] = float(at)
        verdicts.append(limiter.count(first, limit))
    within, refused, reported = RateVerdict.WITHIN, RateVerdict.REFUSED, RateVerdict.FIRST_REFUSAL
    assert verdicts == [within, within, reported, refused, within, refused, within]
    assert limiter.count(second, limit) is within


def test_limiter_forgets_idle_subjects() -> None:
    now = [0.0]
    limiter, limit = SlidingWindowLimiter(lambda: now[0]), RateLimit(calls=1, per_seconds=10)
    for number in range(100):
        limiter.count(caller(subject=f"s{number}"), limit)
    now[0] = 11.0
    limiter.count(caller(subject="last"), limit)
    assert len(limiter._histories) == 1


def test_every_refusal_has_a_message() -> None:
    assert set(REFUSALS) == set(DecisionCode) - {DecisionCode.ALLOWED}


def test_every_served_sdk_module_that_logs_exceptions_is_guarded() -> None:
    root = Path(mcp.__file__).parent
    names = set()
    for part in ("server", "shared"):
        for path in (root / part).rglob("*.py"):
            if re.search(r"logger\.exception\(|exc_info=", path.read_text(encoding="utf-8")):
                names.add(".".join(("mcp", *path.relative_to(root).with_suffix("").parts)))
    assert names - NOT_SERVED == set(GUARDED_LOGGERS)


async def test_server_without_a_token_verifier_serves_nothing() -> None:
    gate = AccessMiddleware(RolePolicyEngine(shipped_policy()), SlidingWindowLimiter(), MemoryAudit())
    async with Client(MCPServer("test", middleware=[gate], log_level=None), mode="2026-07-28") as client:
        with pytest.raises(MCPError, match="Authentication required"):
            await client.list_tools()


async def test_tool_without_the_access_checks_does_not_run() -> None:
    server: MCPServer = MCPServer("test", log_level=None)

    @server.tool()
    async def whoami(ctx: Context) -> str:
        return current_call(ctx.request_context).caller.subject

    async with Client(server) as client:
        assert (await client.call_tool("whoami", {})).is_error

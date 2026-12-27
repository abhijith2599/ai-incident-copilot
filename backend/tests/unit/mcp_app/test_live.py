"""Live scope reads the running system through the live provider."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from copilot.engine.telemetry.live.provider import LiveProvider
from tests.unit.mcp_app.harness import serve

REPO_ROOT = Path(__file__).resolve().parents[4]
# Port 9 of the loopback address has no listener.
NOWHERE = "http://127.0.0.1:9"
UNREACHABLE = {f"{name}_url": NOWHERE for name in ("prometheus", "loki", "jaeger", "alertmanager")}


async def test_live_scope_is_answered_by_the_live_provider_and_its_client_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    closed: list[bool] = []
    read, shut = LiveProvider.log_examples, httpx.AsyncClient.aclose

    async def spy(self: LiveProvider, *args: object) -> object:
        asked.append("live")
        return await read(self, *args)  # type: ignore[arg-type]  # passed through unchanged

    async def note(self: httpx.AsyncClient) -> None:
        closed.append(True)
        await shut(self)

    now = datetime.now(UTC)
    recent = {"start": (now - timedelta(minutes=10)).isoformat(), "end": now.isoformat()}
    monkeypatch.setattr(LiveProvider, "log_examples", spy)
    monkeypatch.setattr(httpx.AsyncClient, "aclose", note)
    async with serve(tmp_path, None, **UNREACHABLE) as served:
        answer = await served.ask("log_errors", {"service": "payments", **recent}, scope="live")
        assert not closed

    assert (asked, answer["status"]) == (["live"], "unavailable")
    assert closed == [True]


def test_the_tool_server_is_told_how_far_back_the_backends_remember() -> None:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    environment = compose["services"]["mcp"]["environment"]

    services = compose["services"]
    assert environment["LOKI_RETENTION"] == services["loki"]["environment"]["LOKI_RETENTION"]
    assert f"retention.time={environment['PROM_RETENTION']}" in str(services["prometheus"]["command"])

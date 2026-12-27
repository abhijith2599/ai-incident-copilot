"""Attack tests of the plan: 21, 22 and the parts of 27 that the files of the repository decide."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.mcp_app import MAX_BODY_BYTES
from tests.unit.engine.mcp_server.access.conftest import written_logs
from tests.unit.engine.mcp_server.access.harness import answer, modern
from tests.unit.mcp_app.harness import SNAPSHOTS, WINDOW, serve

__all__ = ["written_logs"]  # the fixture that captures what the served process would print
LOGS = {"name": "log_errors", "arguments": {"service": "payments", **WINDOW}}
LEAKY_TEXT = "nvapi-abcdefghijklmnopqrstuvwx in /data/private/logs.parquet"
REPO_ROOT = Path(__file__).resolve().parents[4]


def _request(**extra: str) -> tuple[dict[str, Any], dict[str, str]]:
    body, headers = modern("tools/call", LOGS)
    accept = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    return body, headers | accept | extra


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"host": "evil.example"}, 421),
        ({"host": "127.0.0.1:9999"}, 421),
        ({"host": "localhost:8100"}, 421),
        ({"origin": "https://evil.example"}, 403),
        ({"origin": "http://127.0.0.1:8100"}, 403),
        ({"origin": "null"}, 403),
    ],
)
async def test_21_a_forged_host_or_a_foreign_origin_is_refused(
    tmp_path: Path, headers: dict[str, str], status: int
) -> None:
    async with serve(tmp_path) as served, served.http(served.token()) as http:
        body, sent = _request(**headers)
        response = await http.post("/mcp", json=body, headers=sent)

    assert response.status_code == status
    assert served.store.log.entries() == []


async def test_21_both_published_hosts_are_served(tmp_path: Path) -> None:
    async with serve(tmp_path) as served, served.http(served.token()) as http:
        for host in ("127.0.0.1:8100", "mcp:8100"):
            body, sent = _request(host=host)
            assert (await http.post("/mcp", json=body, headers=sent)).status_code == 200


@pytest.mark.parametrize("declared", [True, False])
async def test_21_a_body_over_64_kib_is_refused(tmp_path: Path, declared: bool) -> None:
    large = b" " * (MAX_BODY_BYTES + 1)

    async def chunks() -> Any:  # no content-length, so the size is found while reading
        yield large[:1000]
        yield large[1000:]

    async with serve(tmp_path) as served, served.http(served.token()) as http:
        response = await http.post("/mcp", content=large if declared else chunks(), headers=_request()[1])

    assert response.status_code == 413
    assert served.store.log.entries() == []


async def test_21_a_trailing_slash_is_not_found_and_not_redirected(tmp_path: Path) -> None:
    async with serve(tmp_path) as served, served.http(served.token()) as http:
        body, sent = _request()
        response = await http.post("/mcp/", json=body, headers=sent)

    assert response.status_code == 404
    assert "location" not in response.headers


@pytest.mark.parametrize("bearer", ["not-a-token", "made.up.token"])
async def test_22_a_bad_token_gives_nothing_away(
    tmp_path: Path, written_logs: Callable[[], str], bearer: str
) -> None:
    async with serve(tmp_path) as served, served.http(bearer) as http:
        body, sent = _request()
        response = await http.post("/mcp", json=body, headers=sent)

    assert response.status_code == 401
    seen = response.text + str(response.headers) + written_logs()
    assert bearer not in seen
    assert str(tmp_path) not in seen


async def test_22_a_crashing_tool_gives_nothing_away(
    tmp_path: Path, written_logs: Callable[[], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crash(*_: object) -> None:
        raise RuntimeError(LEAKY_TEXT)

    monkeypatch.setattr(SnapshotProvider, "log_examples", crash)
    async with serve(tmp_path) as served, served.http(served.token()) as http:
        body, sent = _request()
        response = await http.post("/mcp", json=body, headers=sent)

    logs = written_logs()
    assert "RuntimeError in crash" in logs
    result = answer(response)["result"]
    assert result["isError"] is True
    assert result["content"] == [{"type": "text", "text": "The tool failed."}]
    for part in ("nvapi", "logs.parquet", "Traceback"):
        assert part not in response.text + logs


async def test_22_a_broken_snapshot_shows_no_path(tmp_path: Path, written_logs: Callable[[], str]) -> None:
    broken = tmp_path / "snapshots" / "inc-20261201T100000Z-0a1b2c"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("{}", encoding="utf-8")
    async with serve(tmp_path, snapshot_dir=broken.parent) as served, served.http(served.token()) as http:
        body, sent = _request()
        response = await http.post("/mcp", json=body, headers=sent)

    assert "source_unavailable" in response.text
    logs = written_logs()
    assert "snapshot_not_opened" in logs
    for path in (str(tmp_path), tmp_path.as_posix(), SNAPSHOTS.as_posix(), "manifest.json"):
        assert path not in response.text + logs


def _service(name: str) -> dict[str, Any]:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    service: dict[str, Any] = compose["services"][name]
    return service


@pytest.mark.parametrize("name", ["mcp", "migrate"])
def test_27_the_containers_are_locked_down_and_get_no_env_file(name: str) -> None:
    service = _service(name)

    assert "env_file" not in service
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["mem_limit"]
    assert not {"privileged", "cap_add", "network_mode", "secrets", "user"} & set(service)
    assert not [key for key in service["environment"] if "KEY" in key]


def test_27_mounts_are_read_only_and_the_port_stays_local() -> None:
    service = _service("mcp")
    key, *others = service["volumes"]

    assert (key["read_only"], key["target"]) == (True, "/run/mcp/public.pem")
    assert key["source"].endswith("data/mcp-keys/public.pem}")
    assert [volume.rsplit(":", 1)[1] for volume in others] == ["ro", "ro"]
    assert service["ports"] == ["127.0.0.1:8100:8100"]

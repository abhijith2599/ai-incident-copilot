"""Fixtures for tests against the running compose `demo` profile. No telemetry collector is needed."""

import json
import os
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

COMPOSE_FILE = Path(__file__).resolve().parents[4] / "infra" / "compose.yaml"
SETTINGS_FILE = COMPOSE_FILE.parents[1] / "data" / "shoplite-control" / "demo.env"
# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and stalls for seconds.
GATEWAY_URL = "http://127.0.0.1:8101"
TOXIPROXY_URL = "http://127.0.0.1:8474"

Compose = Callable[..., str]
AddLatency = Callable[[str, int], None]


@pytest.fixture(scope="session")
def compose() -> Compose:
    def run(*args: str) -> str:
        command = ["docker", "compose", "-f", str(COMPOSE_FILE), "--profile", "demo", *args]
        result = subprocess.run(command, capture_output=True, check=True, encoding="utf-8", timeout=60)  # noqa: S603
        return result.stdout

    return run


@pytest.fixture
def gateway() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=GATEWAY_URL, timeout=10) as client:
        yield client


def _toxiproxy_headers() -> dict[str, str]:
    """Send the API token the running server was given, if any."""
    token = os.environ.get("TOXIPROXY_AUTH_TOKEN", "")
    if not token and SETTINGS_FILE.is_file():
        lines = SETTINGS_FILE.read_text(encoding="utf-8").splitlines()
        token = dict(line.split("=", 1) for line in lines if "=" in line).get("TOXIPROXY_AUTH_TOKEN", "")
    return {"Authorization": f"Bearer {token}"} if token else {}


@pytest.fixture
def toxiproxy() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=TOXIPROXY_URL, timeout=10, headers=_toxiproxy_headers()) as client:
        yield client


@pytest.fixture
def add_latency(toxiproxy: httpx.Client) -> Iterator[AddLatency]:
    """Slow a proxy down for one test. Skips when a fault is already active; removes only what it added."""
    proxies = toxiproxy.get("/proxies").json()
    faulted = [name for name, proxy in proxies.items() if proxy["toxics"] or not proxy["enabled"]]
    if faulted:
        pytest.skip(f"a fault is already active on {faulted}")
    added: list[str] = []

    def add(proxy: str, latency_ms: int) -> None:
        name = f"it-{uuid.uuid4().hex}"
        added.append(f"/proxies/{proxy}/toxics/{name}")
        toxic = {"name": name, "type": "latency", "attributes": {"latency": latency_ms}}
        toxiproxy.post(f"/proxies/{proxy}/toxics", json=toxic).raise_for_status()

    yield add
    for path in added:
        response = toxiproxy.delete(path)
        if response.status_code != httpx.codes.NOT_FOUND:
            response.raise_for_status()


def json_lines(text: str) -> list[dict[str, Any]]:
    """Parse container output; any line that is not JSON fails the test."""
    return [json.loads(line) for line in text.splitlines() if line.strip()]

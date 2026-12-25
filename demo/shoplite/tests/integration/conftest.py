"""Fixtures for tests against the running compose `demo` profile. No telemetry collector is needed."""

import json
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

COMPOSE_FILE = Path(__file__).resolve().parents[4] / "infra" / "compose.yaml"
# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and stalls for seconds.
GATEWAY_URL = "http://127.0.0.1:8101"
TOXIPROXY_URL = "http://127.0.0.1:8474"

Compose = Callable[..., str]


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


@pytest.fixture
def toxiproxy() -> Iterator[httpx.Client]:
    """The Toxiproxy API; every toxic is removed afterwards."""
    with httpx.Client(base_url=TOXIPROXY_URL, timeout=10) as client:
        try:
            yield client
        finally:
            client.post("/reset").raise_for_status()


def json_lines(text: str) -> list[dict[str, Any]]:
    """Parse container output; any line that is not JSON fails the test."""
    return [json.loads(line) for line in text.splitlines() if line.strip()]

"""Every fault against the running stack (the compose `demo` profile)."""

import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from fault_injector.cli import main
from fault_injector.constants import GROUND_TRUTH_DIR, OPEN_INCIDENTS_NAME, SERVICE_URLS
from fault_injector.open_incidents import OpenIncidents
from fault_injector.paths import state_dir
from shop_control.constants import Service
from shop_control.paths import find_repo_root

pytestmark = pytest.mark.integration

ROOT = find_repo_root(Path(__file__).parent)
RECORDS = ROOT / GROUND_TRUTH_DIR
GATEWAY = SERVICE_URLS[Service.GATEWAY]


@pytest.fixture(autouse=True)
def restored_stack() -> Iterator[None]:
    """Leave the stack healthy, and no record of a test run among the real ones."""
    if OpenIncidents(state_dir(ROOT) / OPEN_INCIDENTS_NAME).records():
        pytest.skip("an incident is open")
    before = set(RECORDS.glob("*.json"))
    yield
    assert main(["clear"]) == 0
    for path in set(RECORDS.glob("*.json")) - before:
        path.unlink()


def _checkout(sku: str = "SKU-001") -> tuple[int, float]:
    body = {"sku": sku, "quantity": 1, "customer_id": "cust-1"}
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    started = time.perf_counter()
    response = httpx.post(f"{GATEWAY}/checkout", json=body, headers=headers, timeout=10, trust_env=False)
    return response.status_code, time.perf_counter() - started


def _inject(capsys: pytest.CaptureFixture[str], fault_id: str) -> Path:
    assert main(["inject", fault_id, "--variation", "1", "--json"]) == 0
    incident_id = json.loads(capsys.readouterr().out)["incident_id"]
    return RECORDS / f"{incident_id}.json"


def test_latency_fault_visible_at_gateway_then_cleared(capsys: pytest.CaptureFixture[str]) -> None:
    record = _inject(capsys, "toxiproxy_latency")
    # 800 ms with 100 ms of jitter either way.
    assert _checkout()[1] >= 0.7
    assert main(["clear"]) == 0
    assert _checkout()[0] == 201
    assert json.loads(record.read_text("utf-8"))["cleared_at"]


def test_bad_redis_url_gives_gateway_5xx_then_cleared(capsys: pytest.CaptureFixture[str]) -> None:
    record = _inject(capsys, "bad_redis_url")
    assert _checkout()[0] == 502
    ready = httpx.get(f"{SERVICE_URLS[Service.INVENTORY]}/readyz", timeout=10, trust_env=False)
    assert (ready.status_code, ready.json()["failing"]) == (503, ["redis"])
    assert main(["clear"]) == 0
    assert _checkout()[0] == 201
    assert json.loads(record.read_text("utf-8"))["cleared_at"]


def test_bad_deploy_gives_gateway_5xx_then_rollback_clears(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["setup"]) == 0
    capsys.readouterr()
    record = _inject(capsys, "bad_deploy")
    assert _checkout("SKU-003")[0] == 502
    assert main(["clear"]) == 0
    assert _checkout("SKU-003")[0] == 201
    assert json.loads(record.read_text("utf-8"))["cleared_at"]

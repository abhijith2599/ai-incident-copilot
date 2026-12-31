"""The faults must match the stack that `infra/` defines."""

import json
from pathlib import Path

from fault_injector.constants import FaultId
from fault_injector.faults import bad_redis_url, toxiproxy_latency
from fault_injector.faults.registry import FAULTS, get_fault
from shop_control.paths import find_repo_root

ROOT = find_repo_root(Path(__file__).parent)


def test_every_fault_id_has_a_fault_with_its_variations() -> None:
    assert set(FAULTS) == set(FaultId)
    for fault_id in FaultId:
        assert get_fault(fault_id).fault_id == fault_id
        count = 5 if fault_id is FaultId.BAD_DEPLOY else 4
        assert set(get_fault(fault_id).variations) == set(range(1, count + 1))


def test_every_slowed_proxy_exists() -> None:
    proxies = json.loads((ROOT / "infra/toxiproxy/proxies.json").read_text("utf-8"))
    names = {proxy["name"] for proxy in proxies}
    assert {variation.proxy for variation in toxiproxy_latency.VARIATIONS.values()} <= names


def test_compose_reads_every_overridden_redis_url() -> None:
    compose = (ROOT / "infra/compose.yaml").read_text("utf-8")
    for service in bad_redis_url.SERVICES:
        assert f"${{SHOPLITE_{service.upper()}_REDIS_URL:-" in compose

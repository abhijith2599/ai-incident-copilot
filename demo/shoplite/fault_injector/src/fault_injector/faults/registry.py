"""Every fault, by id."""

from collections.abc import Mapping
from typing import Final

from fault_injector.constants import FaultId
from fault_injector.faults.bad_deploy import BadDeploy
from fault_injector.faults.bad_redis_url import BadRedisUrl
from fault_injector.faults.base import Fault
from fault_injector.faults.toxiproxy_latency import ToxiproxyLatency

FAULTS: Final[Mapping[FaultId, Fault]] = {
    FaultId.TOXIPROXY_LATENCY: ToxiproxyLatency(),
    FaultId.BAD_REDIS_URL: BadRedisUrl(),
    FaultId.BAD_DEPLOY: BadDeploy(),
}


def get_fault(fault_id: FaultId) -> Fault:
    """Return the fault with this id."""
    return FAULTS[fault_id]

"""The `ShopCatalogue` of ShopLite: its deploy tags, the settings with a default and the managed addresses.

The defaults and addresses are those of `infra/compose.yaml` and `shop_control`, which no image of the copilot
has; a test compares them.
"""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from copilot.core.logging import get_logger
from copilot.engine.actions.action import FULL_COMMIT_PATTERN
from copilot.engine.actions.options import KnownDeploy, KnownSetting, ShopCatalogue
from copilot.engine.telemetry.models import DeployMarker
from copilot.engine.telemetry.sources.deploys import GitTagDeploySource

SETTINGS: Final = (
    KnownSetting(service="orders", setting="REDIS_URL", default="redis://shoplite-redis:6379/0"),
    KnownSetting(service="inventory", setting="REDIS_URL", default="redis://redis-upstream:16379/0"),
)
MANAGED_ADDRESSES: Final = frozenset(
    {
        "orders-upstream:18102",
        "inventory-upstream:18104",
        "payments-upstream:18103",
        "inventory-upstream:18204",
        "redis-upstream:16379",
    }
)
_FULL_RE: Final = re.compile(FULL_COMMIT_PATTERN)
log = get_logger(__name__)


def catalogue_of(markers: Iterable[DeployMarker]) -> ShopCatalogue:
    """The catalogue with these deploys. One without a full commit id cannot be named and is left out."""
    deploys = []
    for marker in sorted(markers, key=lambda item: item.deployed_at):
        if not _FULL_RE.fullmatch(marker.commit_sha):
            log.warning("deploy_without_full_commit", service=marker.service)
            continue
        previous = marker.previous_sha
        deploys.append(
            KnownDeploy(
                service=marker.service,
                commit=marker.commit_sha,
                previous_commit=previous if previous and _FULL_RE.fullmatch(previous) else None,
                deployed_at=marker.deployed_at,
            )
        )
    return ShopCatalogue(deploys=tuple(deploys), settings=SETTINGS, addresses=MANAGED_ADDRESSES)


async def live_catalogue(deploy_repo: Path) -> ShopCatalogue:
    """The catalogue of the running shop. Reads the deploy repository with git and changes nothing.

    Raises:
        TelemetrySourceError: The repository cannot be read.
    """
    return catalogue_of(await GitTagDeploySource(deploy_repo).history())

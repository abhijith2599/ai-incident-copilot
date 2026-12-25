"""A release that breaks a service."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fault_injector.constants import FaultId, Service
from fault_injector.deploy_repo import DeployRepo
from fault_injector.faults.base import FaultContext, InjectionResult

PATCHES: Final = Path(__file__).parent / "patches"


@dataclass(frozen=True)
class DeployVariation:
    """The change, and the ordinary releases of other services around it."""

    service: Service
    message: str
    defect: str
    shipped_before: Service | None = None
    shipped_after: Service | None = None


# The error alert pages when more than 20 % of one route's requests fail. Under the baseline load:
# 1 pages (checkout fails for 11 of the 20 products), 3 pages (every checkout fails), and
# 4 pages (product pages fail on a cache hit).
# 2 does not page: checkout fails only for the three products that cost 100 or more with tax.
VARIATIONS: Final[Mapping[int, DeployVariation]] = {
    1: DeployVariation(
        Service.PAYMENTS,
        "refactor rounding helper",
        "round_amount has no case for a fraction below half a cent",
    ),
    2: DeployVariation(
        Service.PAYMENTS,
        "share one decimal context for amounts",
        "round_amount allows four significant digits, so amounts of 100 or more fail",
        shipped_before=Service.GATEWAY,
    ),
    3: DeployVariation(
        Service.ORDERS,
        "simplify total calculation",
        "orders reads a field that the payments response does not have",
        shipped_after=Service.INVENTORY,
    ),
    4: DeployVariation(
        Service.INVENTORY,
        "tidy stock parsing",
        "get_stock cannot parse the JSON text it reads from the cache",
        shipped_after=Service.GATEWAY,
    ),
}
MESSAGES: Final = frozenset(variation.message for variation in VARIATIONS.values())


def active_changes(repo: DeployRepo) -> list[str]:
    """Return the breaking commits that have not been reverted.

    The commit subject identifies them, so the repo itself holds no hint about which change is the bad one.
    """
    return repo.unreverted(MESSAGES) if repo.exists() else []


class BadDeploy:
    """Commits a breaking change with an ordinary message and deploys it."""

    fault_id = FaultId.BAD_DEPLOY
    variations = VARIATIONS

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Deploy the change. It takes effect when Docker starts the replacement container."""
        chosen = VARIATIONS[variation]
        previous = ctx.deployer.current(chosen.service)
        if chosen.shipped_before is not None:
            ctx.deployer.ship_change(chosen.shipped_before)
        patch = PATCHES / f"bad_deploy_v{variation}.patch"
        sha = ctx.deployer.repo.commit_patch(patch, chosen.message, ctx.now())
        deployed = ctx.deployer.deploy(chosen.service, sha)
        if chosen.shipped_after is not None:
            ctx.deployer.ship_change(chosen.shipped_after)
        return InjectionResult(
            root_cause_service=chosen.service,
            root_cause=f"The latest release of {chosen.service} is broken: {chosen.defect}.",
            expected_action={
                "type": "rollback_service",
                "service": chosen.service.value,
                "sha": previous.sha,
            },
            params={"service": chosen.service.value, "sha": sha, "previous_sha": previous.sha},
            started_at=deployed.deployed_at,
        )

    def clear(self, ctx: FaultContext) -> bool:
        """Roll the broken service back, restore the others to their last deploy, then revert the commit.

        The revert comes last: until then the commit still marks the fault as active for a repeated `clear`.
        """
        repo = ctx.deployer.repo
        if not repo.exists():
            return False
        active = active_changes(repo)
        for service in Service:
            last = repo.last_deploy(service)
            if last is None:
                continue
            if last.sha in active and last.previous_sha is not None:
                ctx.deployer.deploy(service, last.previous_sha)
            else:
                ctx.deployer.restore(service)
        for sha in active:
            repo.revert(sha, ctx.now())
        return bool(active)

"""A release that breaks a service."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final

from fault_injector.constants import DecoyKind, FaultId, Symptom
from fault_injector.deployer import Deployer
from fault_injector.faults.base import FaultContext, InjectionResult
from shop_control.constants import Service

PATCHES: Final = Path(__file__).parent / "patches"


@dataclass(frozen=True)
class DeployVariation:
    """The service, what the patch breaks, and text that only the patch contains."""

    service: Service
    defect: str
    markers: tuple[str, ...]
    categories: tuple[str, ...] = ("code_change",)
    carries_text: bool = True
    symptom: Symptom = Symptom.ERROR_RATE


# The error alert pages when more than 20 % of one route's requests fail. Under the baseline load:
# 1 checkout fails for 11 of the 20 products, 2 for 19 of them, 3 every checkout fails,
# 4 product pages fail on a cache hit, 5 every checkout fails once five have used up the pool.
VARIATIONS: Final[Mapping[int, DeployVariation]] = {
    1: DeployVariation(
        Service.PAYMENTS, "round_amount has no case for a fraction below half a cent", ("HALF_CENT",)
    ),
    2: DeployVariation(
        Service.PAYMENTS,
        "round_amount allows three significant digits, so amounts of 10 or more fail",
        ("MONEY_CONTEXT",),
    ),
    3: DeployVariation(
        Service.ORDERS,
        "orders reads a field that the payments response does not have",
        ('payment["total"]',),
    ),
    4: DeployVariation(
        Service.INVENTORY,
        "get_stock cannot parse the JSON text it reads from the cache",
        ("model_validate(cached)",),
    ),
    # A checkout fails before it reaches inventory, so it cannot carry a text there.
    5: DeployVariation(
        Service.PAYMENTS,
        "mark_charged keeps the connection it takes, so the pool runs out",
        ("await self._pool.acquire(",),
        categories=("code_change", "connection_pool"),
        carries_text=False,
    ),
}


def commit_breaking_change(deployer: Deployer, variation: int, announce: Callable[[str], None]) -> str:
    """Commit the patch of a variation; `announce` gets the commit id before the history contains it."""
    patch = PATCHES / f"bad_deploy_v{variation}.patch"
    message = deployer.next_message(VARIATIONS[variation].service)
    return deployer.repo.commit_patch(patch, message, deployer.now(), announce)


def changed_service(deployer: Deployer, sha: str) -> Service:
    """Return the service whose file a breaking commit changes."""
    (path,) = deployer.repo.git("diff", "--name-only", f"{sha}~1", sha).split()
    return Service(Path(path).parent.name)


class BadDeploy:
    """Commits a breaking change with an ordinary message and deploys it."""

    fault_id = FaultId.BAD_DEPLOY
    variations = VARIATIONS
    looks_like: DecoyKind | None = DecoyKind.RELEASE

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Deploy the change. It takes effect when Docker starts the replacement container."""
        chosen = VARIATIONS[variation]
        previous = ctx.deployer.current(chosen.service)
        sha = commit_breaking_change(ctx.deployer, variation, announce=ctx.breaking.add)
        deployed = ctx.deployer.deploy(chosen.service, sha)
        return InjectionResult(
            root_cause_service=chosen.service,
            root_cause=f"The latest release of {chosen.service} is broken: {chosen.defect}.",
            expected_action={
                "type": "rollback_service",
                "service": chosen.service.value,
                "to_commit": previous.sha,
            },
            accepted_categories=chosen.categories,
            params={"service": chosen.service.value, "sha": sha, "previous_sha": previous.sha},
            started_at=deployed.deployed_at,
        )

    def clear(self, ctx: FaultContext) -> bool:
        """Undo the breaking commits with ordinary releases and restore every other service.

        A commit stays marked as breaking until the end, so `clear` can be repeated.
        """
        repo = ctx.deployer.repo
        if not repo.exists():
            return False
        active = ctx.breaking.active()
        for sha, undone_by in active.items():
            # A run killed before the commit was published left only the mark.
            if repo.is_included(sha, repo.head()):
                self._undo(ctx, sha, undone_by)
        for service in Service:
            if repo.last_deploy(service) is not None:
                ctx.deployer.restore(service)
        for sha in active:
            ctx.breaking.remove(sha)
        return bool(active)

    def _undo(self, ctx: FaultContext, sha: str, undone_by: str | None) -> None:
        """Reverse the commit and redeploy every service whose release contains it, the broken one first.

        The other services never ran the broken code, but the diff of their next release would show it.
        """
        repo, message = ctx.deployer.repo, ctx.deployer.next_message(changed_service(ctx.deployer, sha))
        if undone_by is None or not repo.is_included(undone_by, repo.head()):
            undone_by = repo.undo(sha, message, ctx.now(), announce=partial(ctx.breaking.mark_undone, sha))
        deploys = [last for service in Service if (last := repo.last_deploy(service)) is not None]
        for last in sorted(deploys, key=lambda deploy: deploy.sha != sha):
            if repo.is_included(sha, last.sha) and not repo.is_included(undone_by, last.sha):
                ctx.deployer.deploy(last.service, repo.head())

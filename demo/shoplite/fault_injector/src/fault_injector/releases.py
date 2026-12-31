"""The use cases around ordinary operations: prepare the machine, ship a harmless change, restart a service.

The caller holds the machine's lock.
"""

from datetime import datetime

from fault_injector.constants import SHOPLITE_SOURCE
from fault_injector.errors import InjectorError
from fault_injector.faults.bad_deploy import changed_service
from fault_injector.faults.base import FaultContext
from fault_injector.injector import Workspace, require_clean
from shop_control.constants import Service
from shop_control.deploy_log import DeployRecord


def set_up(workspace: Workspace, ctx: FaultContext) -> list[DeployRecord]:
    """Create or update the release history and deploy it; does nothing the second time."""
    require_clean(workspace, ctx)
    workspace.control.ensure_proxy_token()
    ctx.compose.apply_proxy_token()
    return ctx.deployer.set_up(workspace.root / SHOPLITE_SOURCE)


def release(ctx: FaultContext, service: Service) -> DeployRecord:
    """Ship an ordinary change of one service, also while an incident is open.

    Raises:
        InjectorError: the service runs a broken release, which a newer one would hide from `clear`, or a
            new release would ship a breaking change of it that is not undone.
    """
    if ctx.deployer.current(service).sha in ctx.breaking.active() or _is_broken_on_main(ctx, service):
        raise InjectorError(f"{service} cannot be released now; run `clear` first")
    return ctx.deployer.ship_change(service)


def _is_broken_on_main(ctx: FaultContext, service: Service) -> bool:
    repo = ctx.deployer.repo
    head = repo.head()
    return any(
        repo.is_included(sha, head)
        and not (undone_by and repo.is_included(undone_by, head))
        and changed_service(ctx.deployer, sha) == service
        for sha, undone_by in ctx.breaking.active().items()
    )


def restart(ctx: FaultContext, service: Service) -> datetime:
    """Start one service again with the settings it has, also while an incident is open; return the start.

    The container is replaced, not restarted in place: a changed setting replaces it too, and the container
    id in the logs would tell the two apart.
    """
    return ctx.compose.recreate(service, changing=(), force=True).started_at

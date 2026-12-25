"""The use cases around ordinary releases: prepare the machine, ship a harmless change."""

from fault_injector.constants import SHOPLITE_SOURCE, Service
from fault_injector.deploy_repo import DeployRecord
from fault_injector.errors import InjectorError
from fault_injector.faults.bad_deploy import active_changes
from fault_injector.faults.base import FaultContext
from fault_injector.injector import Workspace, require_clean
from fault_injector.locking import exclusive_lock


def set_up(workspace: Workspace, ctx: FaultContext) -> list[DeployRecord]:
    """Create or update the release history and deploy it; does nothing the second time."""
    with exclusive_lock(workspace.lock):
        require_clean(workspace, ctx)
        return ctx.deployer.set_up(workspace.root / SHOPLITE_SOURCE)


def release(workspace: Workspace, ctx: FaultContext, service: Service) -> DeployRecord:
    """Ship an ordinary change of one service, also while an incident is open.

    Raises:
        InjectorError: the service runs a broken release. A newer one would hide it from `clear`.
    """
    with exclusive_lock(workspace.lock):
        if ctx.deployer.current(service).sha in active_changes(ctx.deployer.repo):
            raise InjectorError(f"{service} cannot be released now; run `clear` first")
        return ctx.deployer.ship_change(service)

"""The use cases: inject one fault, clear everything, report the state.

The caller holds the workspace lock while it changes something.
"""

from dataclasses import dataclass, field
from pathlib import Path

from fault_injector.constants import OPEN_INCIDENTS_NAME, RECOVERED_AT_NAME, FaultId
from fault_injector.errors import InjectorError, OpenIncidentError
from fault_injector.faults.base import Fault, FaultContext, InjectionResult
from fault_injector.faults.registry import FAULTS
from fault_injector.ground_truth import GroundTruth, close, write_ground_truth
from fault_injector.incident import new_incident_id
from fault_injector.open_incidents import OpenIncidents
from fault_injector.paths import record_path
from shop_control.constants import CONTROL_DIR
from shop_control.interrupts import hold_interrupts
from shop_control.times import format_utc
from shop_control.workspace import ControlDir

PRECHECK_TIMEOUT_S = 15
RECOVERY_TIMEOUT_S = 90


@dataclass(frozen=True)
class Workspace:
    """The checkout that gets the ground truth, and the state all checkouts of this machine share."""

    root: Path
    state_dir: Path

    @property
    def control(self) -> ControlDir:
        """The lock and the settings file. Beside the state folder, which holds the answers."""
        return ControlDir(self.state_dir.with_name(Path(CONTROL_DIR).name), self.state_dir)

    @property
    def open_incidents(self) -> OpenIncidents:
        """The incidents nobody has cleared yet."""
        return OpenIncidents(self.state_dir / OPEN_INCIDENTS_NAME)

    @property
    def recovered_at(self) -> Path:
        """The file with the time of the last confirmed recovery."""
        return self.state_dir / RECOVERED_AT_NAME


@dataclass(frozen=True)
class Status:
    """Open incident ids and everything that is currently wrong with the stack."""

    open_incidents: list[str]
    problems: list[str]


@dataclass(frozen=True)
class ClearResult:
    """What `clear` did with the records once the stack was healthy."""

    closed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


def _altered(ctx: FaultContext) -> list[str]:
    proxies = [f"proxy {name} is altered" for name in ctx.toxiproxy.altered_proxies()]
    return proxies + [f"release {sha[:12]} is not undone" for sha in ctx.breaking.active()]


def require_no_incident(workspace: Workspace) -> None:
    """Refuse to go on while an incident is open, wherever it was injected from."""
    open_ids = list(workspace.open_incidents.records())
    if open_ids:
        raise OpenIncidentError(f"{open_ids[0]} is still open; run `clear` first")


def require_clean(workspace: Workspace, ctx: FaultContext) -> None:
    """Refuse to go on while an incident is open or a fault is active, or while the shop is unhealthy."""
    require_no_incident(workspace)
    altered = _altered(ctx)
    if altered:
        raise InjectorError(f"{', '.join(altered)}; run `clear` first")
    ctx.stack.wait_until_ready(PRECHECK_TIMEOUT_S)


def _verify_recovery(ctx: FaultContext) -> None:
    altered = _altered(ctx)
    if altered:
        raise InjectorError(", ".join(altered))
    ctx.stack.wait_until_healthy(RECOVERY_TIMEOUT_S)


def _record(root: Path, fault: Fault, variation: int, result: InjectionResult) -> GroundTruth:
    incident_id = new_incident_id(result.started_at)
    while record_path(root, incident_id).exists():
        incident_id = new_incident_id(result.started_at)
    return GroundTruth(
        incident_id=incident_id,
        fault_id=fault.fault_id,
        variation=variation,
        root_cause_service=result.root_cause_service,
        root_cause=result.root_cause,
        expected_action=result.expected_action,
        accepted_categories=result.accepted_categories,
        params=result.params,
        started_at=result.started_at,
    )


def _open(workspace: Workspace, truth: GroundTruth) -> None:
    """Remember the incident before writing its record, so a crash in between cannot hide the fault."""
    path = record_path(workspace.root, truth.incident_id)
    workspace.open_incidents.add(truth.incident_id, path)
    write_ground_truth(workspace.root, truth)


def _discard(workspace: Workspace, truth: GroundTruth) -> None:
    record_path(workspace.root, truth.incident_id).unlink(missing_ok=True)
    workspace.open_incidents.remove(truth.incident_id)


def _roll_back(
    workspace: Workspace, ctx: FaultContext, fault: Fault, truth: GroundTruth | None, cause: BaseException
) -> None:
    """Undo the fault, then its record: if undoing fails, the record still matches the active fault."""
    try:
        with hold_interrupts():
            fault.clear(ctx)
            if truth is not None:
                _discard(workspace, truth)
        _verify_recovery(ctx)
    except Exception as exc:  # whatever went wrong, the operator must learn that a fault may be active
        reason = str(cause) or type(cause).__name__
        raise InjectorError(
            f"{reason}. The rollback failed too: {str(exc) or type(exc).__name__}. "
            "Run `clear` before anything else"
        ) from cause


def inject(workspace: Workspace, ctx: FaultContext, fault: Fault, variation: int) -> GroundTruth:
    """Inject a fault into a healthy stack and write its ground truth; on any failure undo it.

    Raises:
        RefusedError: an earlier incident is still open.
        InjectorError: the stack was not healthy, or the fault did not take effect.
    """
    require_clean(workspace, ctx)
    truth: GroundTruth | None = None
    try:
        truth = _record(workspace.root, fault, variation, fault.inject(ctx, variation))
        with hold_interrupts():
            _open(workspace, truth)
    except BaseException as exc:  # Ctrl+C included: a fault without ground truth must not stay active
        _roll_back(workspace, ctx, fault, truth, exc)
        raise
    return truth


def _clear_faults(ctx: FaultContext) -> set[FaultId]:
    """Try to undo every fault, even after one of them failed; return those that were active."""
    active, errors = set(), []
    for fault in FAULTS.values():
        try:
            with hold_interrupts():
                if fault.clear(ctx):
                    active.add(fault.fault_id)
        except Exception as exc:  # reported below, after every fault has had its turn
            errors.append(str(exc) or type(exc).__name__)
    if errors:
        raise InjectorError("; ".join(errors))
    return active


def _close_incidents(workspace: Workspace, ctx: FaultContext, active: set[FaultId]) -> ClearResult:
    result, cleared_at = ClearResult(), ctx.now()
    for incident_id, path in workspace.open_incidents.records().items():
        if not path.exists():
            result.warnings.append(f"the record of {incident_id} is gone ({path})")
            workspace.open_incidents.remove(incident_id)
            continue
        try:
            truth = close(path, cleared_at)
        except InjectorError as exc:
            result.unreadable.append(str(exc))
            continue
        if truth.fault_id not in active:
            result.warnings.append(f"{incident_id} was no longer active, so its cleared_at may be late")
        workspace.open_incidents.remove(incident_id)
        result.closed.append(incident_id)
    return result


def clear(workspace: Workspace, ctx: FaultContext) -> ClearResult:
    """Undo every fault, confirm the recovery, and only then look at the records.

    Raises:
        InjectorError: a fault could not be undone, or the stack did not recover; every incident stays open.
    """
    was_open = bool(workspace.open_incidents.records())
    active = _clear_faults(ctx)
    _verify_recovery(ctx)
    if active or was_open:
        workspace.recovered_at.write_text(format_utc(ctx.now()), encoding="utf-8")
    return _close_incidents(workspace, ctx, active)


def status(workspace: Workspace, ctx: FaultContext) -> Status:
    """Look, without changing anything."""
    problems = _altered(ctx) + ctx.stack.readiness_problems()
    return Status(open_incidents=list(workspace.open_incidents.records()), problems=problems)

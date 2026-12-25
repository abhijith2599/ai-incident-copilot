"""The use cases: inject one fault, clear everything, report the state."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fault_injector.errors import InjectorError, OpenIncidentError
from fault_injector.faults.base import Fault, FaultContext, InjectionResult
from fault_injector.faults.registry import FAULTS
from fault_injector.ground_truth import GroundTruth, close, discard, find_open, write_ground_truth
from fault_injector.incident import new_incident_id, random_suffix
from fault_injector.interrupts import hold_interrupts

PRECHECK_ATTEMPTS = 5
RECOVERY_ATTEMPTS = 60


@dataclass(frozen=True)
class Status:
    """Open incident ids and everything that is currently wrong with the stack."""

    open_incidents: list[str]
    problems: list[str]


def _altered(ctx: FaultContext) -> list[str]:
    return [f"proxy {name} is altered" for name in ctx.toxiproxy.altered_proxies()]


def _require_clean(root: Path, ctx: FaultContext) -> None:
    open_incidents = find_open(root)
    if open_incidents:
        raise OpenIncidentError(f"{open_incidents[0].incident_id} is still open; run `clear` first")
    altered = _altered(ctx)
    if altered:
        raise InjectorError(f"{', '.join(altered)}; run `clear` first")
    ctx.stack.wait_until_healthy(PRECHECK_ATTEMPTS)


def _verify_recovery(ctx: FaultContext) -> None:
    altered = _altered(ctx)
    if altered:
        raise InjectorError(", ".join(altered))
    ctx.stack.wait_until_healthy(RECOVERY_ATTEMPTS)


def _record(fault: Fault, variation: int, result: InjectionResult, rand: Callable[[], str]) -> GroundTruth:
    return GroundTruth(
        incident_id=new_incident_id(result.started_at, rand),
        fault_id=fault.fault_id,
        variation=variation,
        root_cause_service=result.root_cause_service,
        root_cause=result.root_cause,
        expected_action=result.expected_action,
        params=result.params,
        started_at=result.started_at,
    )


def _roll_back(fault: Fault, ctx: FaultContext, cause: BaseException) -> None:
    with hold_interrupts():
        try:
            fault.clear(ctx)
            _verify_recovery(ctx)
        except InjectorError as exc:
            reason = str(cause) or type(cause).__name__
            raise InjectorError(
                f"{reason}. The rollback failed too: {exc}. Run `clear` before anything else"
            ) from cause


def inject(
    root: Path, ctx: FaultContext, fault: Fault, variation: int, rand: Callable[[], str] = random_suffix
) -> GroundTruth:
    """Inject a fault into a healthy stack and write its ground truth; on any failure undo it.

    Raises:
        OpenIncidentError: an earlier incident is still open.
        InjectorError: the stack was not healthy, or the fault did not take effect.
    """
    _require_clean(root, ctx)
    truth: GroundTruth | None = None
    try:
        truth = _record(fault, variation, fault.inject(ctx, variation), rand)
        with hold_interrupts():
            write_ground_truth(root, truth)
    except BaseException as exc:  # Ctrl+C included: a fault without ground truth must not stay active
        # An InjectorError here means the id was taken, so that record belongs to another incident.
        if truth is not None and not isinstance(exc, InjectorError):
            discard(root, truth.incident_id)
        _roll_back(fault, ctx, exc)
        raise
    return truth


def clear(root: Path, ctx: FaultContext) -> list[str]:
    """Undo every fault, confirm the recovery, then close and return the open incidents."""
    open_incidents = find_open(root)
    for fault in FAULTS.values():
        fault.clear(ctx)
    _verify_recovery(ctx)
    cleared_at = ctx.now()
    for truth in open_incidents:
        close(root, truth.incident_id, cleared_at)
    return [truth.incident_id for truth in open_incidents]


def status(root: Path, ctx: FaultContext) -> Status:
    """Look, without changing anything."""
    problems = _altered(ctx) + ctx.stack.readiness_problems()
    return Status(open_incidents=[truth.incident_id for truth in find_open(root)], problems=problems)

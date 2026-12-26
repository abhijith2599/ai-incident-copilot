"""One recording from the quiet period to the checked snapshot."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from fault_injector import injector, releases
from fault_injector.constants import RECORDINGS_NAME, DecoyKind
from fault_injector.errors import InjectorError, RefusedError
from fault_injector.faults.base import FaultContext
from fault_injector.faults.registry import FAULTS
from fault_injector.ground_truth import Decoy, GroundTruth, add_circumstances
from fault_injector.incident import format_utc
from fault_injector.injector import Workspace
from fault_injector.paths import record_path
from fault_injector.recording.exporter import AFTER_ALERT_S, Exporter
from fault_injector.recording.host import HostMonitor
from fault_injector.recording.journal import Journal
from fault_injector.recording.quiet import QuietCheck
from fault_injector.recording.rehearsal import build_ahead
from fault_injector.recording.schedule import Case, PlannedDecoy, plan_case
from fault_injector.recording.telemetry import Telemetry

QUIET_TIMEOUT: Final = timedelta(minutes=90)
QUIET_POLL_S: Final = 30.0
ALERT_TIMEOUT: Final = timedelta(minutes=8)
ALERT_POLL_S: Final = 5.0
# Above 50 % the shop is visibly slower (docs/benchmarks/shoplite-baseline.md).
MAX_CPU_MEAN_PERCENT: Final = 50.0
CLEAR_ATTEMPTS: Final = 5
CLEAR_RETRY_S: Final = 60.0
# A pending alert this shortly before the fault would start the clock of the real one.
CALM: Final = timedelta(minutes=2)


def foreign_markers(case: Case) -> list[str]:
    """Return the texts that only other faults leave behind."""
    own = case.fault.variations[case.variation].markers
    every = [variation.markers for fault in FAULTS.values() for variation in fault.variations.values()]
    return sorted({text for markers in every for text in markers} - set(own))


@dataclass(frozen=True)
class Recorder:
    """Makes recordings one after the other. The caller holds the workspace lock."""

    workspace: Workspace
    ctx: FaultContext
    telemetry: Telemetry
    exporter: Exporter
    quiet: QuietCheck
    journal: Journal
    report: Callable[[str], None]
    host: HostMonitor

    def record(self, case: Case, attempts: int) -> bool:
        """Record a case unless that is already done; return whether there is a usable snapshot.

        Raises:
            RefusedError: nothing can be recorded from this checkout or stack as it is.
            InjectorError: the stack could not be brought back to normal, so no further case may start.
        """
        done = self.journal.finished(case)
        if done is not None:
            self.report(f"{case.name}: already recorded as {done}")
            return True
        self.recover()
        for attempt in range(1, attempts + 1):
            try:
                incident_id = self._attempt(case)
            except (RefusedError, KeyboardInterrupt):
                self.recover()
                raise
            except InjectorError as exc:
                self.report(f"{case.name}: attempt {attempt} failed: {exc}")
                self.recover()
                continue
            self.report(f"{case.name}: recorded as {incident_id}")
            return True
        return False

    def recover(self) -> None:
        """Clean up after a recording that did not finish, also one of a killed process."""
        if not self.journal.is_running():
            return
        incident_id = self.journal.running_incident()
        open_ids = list(self.workspace.open_incidents.records())
        self._clear_patiently()
        for unusable in {*open_ids, *([incident_id] if incident_id else [])}:
            self.exporter.discard(unusable)
            record_path(self.workspace.root, unusable).unlink(missing_ok=True)
        self.journal.stop()

    def _clear_patiently(self) -> None:
        """A busy laptop can miss the deadline of one `clear`, and that must not end a night of recordings."""
        for _ in range(CLEAR_ATTEMPTS - 1):
            try:
                injector.clear(self.workspace, self.ctx)
            except InjectorError as exc:
                self.report(f"not healthy yet: {exc}")
                self.host.sleep(CLEAR_RETRY_S)
            else:
                return
        injector.clear(self.workspace, self.ctx)

    def _attempt(self, case: Case) -> str:
        dirty = self.exporter.dirty_reason()
        if dirty is not None:
            raise RefusedError(dirty)
        injector.require_no_incident(self.workspace)
        build_ahead(case, replace(self.ctx.deployer, rng=case.rng()))
        self._wait_until_quiet(case)
        injector.require_clean(self.workspace, self.ctx)
        self.journal.start()
        ctx = replace(self.ctx, deployer=replace(self.ctx.deployer, rng=case.rng()))
        truth = self._stage(case, ctx)
        path = record_path(self.workspace.root, truth.incident_id)
        self.exporter.export(truth.incident_id, truth.started_at)
        self.report(f"{case.name}: exported, clearing")
        injector.clear(self.workspace, ctx)
        self.exporter.check(truth.incident_id, path, foreign_markers(case))
        self.journal.finish(case, truth.incident_id)
        return truth.incident_id

    def _stage(self, case: Case, ctx: FaultContext) -> GroundTruth:
        """Run the harmless events and the fault, and wait for the alert."""
        planned = plan_case(case)
        baseline_p95_ms = self.quiet.baseline_p95_ms()
        self.host.start()
        begin = ctx.now()
        fault_at = begin + timedelta(seconds=-planned[0].offset_s)
        decoys = self._run_decoys(ctx, [decoy for decoy in planned if decoy.offset_s < 0], fault_at)
        self._sleep_until(fault_at)
        self._require_calm(begin)
        truth = injector.inject(self.workspace, ctx, case.fault, case.variation)
        self.journal.start(truth.incident_id)
        self.report(f"{case.name}: injected at {format_utc(truth.started_at)}")
        after = [decoy for decoy in planned if decoy.offset_s > 0]
        decoys += self._run_decoys(ctx, after, truth.started_at)
        alert_at = self._wait_for_alert(truth.started_at)
        self.report(f"{case.name}: alert at {format_utc(alert_at)}")
        self._sleep_until(alert_at + timedelta(seconds=AFTER_ALERT_S))
        load = self.host.load(baseline_p95_ms)
        self.report(f"{case.name}: host CPU {load.cpu_mean_percent} % (max {load.cpu_max_percent} %)")
        if load.cpu_mean_percent > MAX_CPU_MEAN_PERCENT:
            raise InjectorError(f"the host was too busy ({load.cpu_mean_percent} % CPU)")
        add_circumstances(record_path(self.workspace.root, truth.incident_id), case.seed, decoys, load)
        return truth

    def _run_decoys(
        self, ctx: FaultContext, planned: Sequence[PlannedDecoy], fault_at: datetime
    ) -> list[Decoy]:
        done = []
        for decoy in planned:
            self._sleep_until(fault_at + timedelta(seconds=decoy.offset_s))
            done.append(_run_decoy(ctx, decoy))
            self.report(f"{decoy.kind} of {decoy.service} at {format_utc(done[-1].at)}")
        return done

    def _wait_until_quiet(self, case: Case) -> None:
        deadline, last = self.ctx.now() + QUIET_TIMEOUT, ""
        while problems := self.quiet.problems():
            if self.ctx.now() > deadline:
                raise InjectorError(f"the shop did not become quiet: {', '.join(problems)}")
            if (text := ", ".join(problems)) != last:
                self.report(f"{case.name}: waiting: {text}")
                last = text
            self.host.sleep(QUIET_POLL_S)

    def _require_calm(self, begin: datetime) -> None:
        now = self.ctx.now()
        alerts = self.telemetry.alerts_since(begin, now)
        alerts += self.telemetry.alerts_since(now - CALM, now, pending=True)
        if alerts:
            raise InjectorError(f"{alerts[0]} was active before the fault")

    def _wait_for_alert(self, since: datetime) -> datetime:
        while (alert_at := self.telemetry.alert_firing_since(since)) is None:
            if self.ctx.now() > since + ALERT_TIMEOUT:
                raise InjectorError("no alert fired")
            self.host.sleep(ALERT_POLL_S)
        return alert_at

    def _sleep_until(self, moment: datetime) -> None:
        self.host.sleep(max((moment - self.ctx.now()).total_seconds(), 0))


def _run_decoy(ctx: FaultContext, decoy: PlannedDecoy) -> Decoy:
    if decoy.kind is DecoyKind.RESTART:
        return Decoy(kind=decoy.kind, service=decoy.service, at=releases.restart(ctx, decoy.service))
    record = releases.release(ctx, decoy.service)
    return Decoy(kind=decoy.kind, service=decoy.service, at=record.deployed_at, sha=record.sha)


def journal_dir(workspace: Workspace) -> Path:
    """Return the private folder with the progress of all recordings on this machine."""
    return workspace.state_dir / RECORDINGS_NAME

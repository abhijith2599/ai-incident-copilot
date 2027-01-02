"""One recording from the quiet period to the checked snapshot."""

import re
import shutil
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
from fault_injector.ground_truth import Circumstances, Decoy, add_circumstances, read_ground_truth
from fault_injector.injector import Workspace
from fault_injector.recording.exporter import AFTER_ALERT_S, WINDOW_MINUTES, Exporter
from fault_injector.recording.host import HostMonitor, overload
from fault_injector.recording.journal import Journal, Recording
from fault_injector.recording.odd_orders import HOSTILE_TEXTS, OddOrders, texts_for
from fault_injector.recording.quiet import QuietCheck
from fault_injector.recording.rehearsal import build_ahead
from fault_injector.recording.schedule import Case, PlannedDecoy, plan_case
from fault_injector.recording.telemetry import Telemetry
from shop_control.times import format_utc

QUIET_TIMEOUT: Final = timedelta(minutes=90)
QUIET_POLL_S: Final = 30.0
NUMBER: Final = re.compile(r"\d+")
ALERT_TIMEOUT: Final = timedelta(minutes=8)
ALERT_POLL_S: Final = 5.0
RECOVER_ATTEMPTS: Final = 5
RECOVER_RETRY_S: Final = 60.0
# A pending alert this shortly before the fault would start the clock of the real one.
CALM: Final = timedelta(minutes=2)


def foreign_markers(case: Case) -> list[str]:
    """Return the texts that only other faults leave behind."""
    own = case.fault.variations[case.variation].markers
    every = [variation.markers for fault in FAULTS.values() for variation in fault.variations.values()]
    hostile = () if case.has_text else HOSTILE_TEXTS
    return sorted({text for markers in every for text in markers} - set(own)) + list(hostile)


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
    order: Callable[[str], None]  # one checkout for a product number
    is_public: bool = False  # for a recording whose answer everybody can read

    def record(self, case: Case, attempts: int) -> bool:
        """Record a case unless that is already done; return whether there is a usable snapshot.

        Raises:
            RefusedError: nothing can be recorded from this checkout or stack as it is.
            Exception: the stack could not be brought back to normal, so no further case may start.
        """
        done = self.journal.finished(case)
        if done is not None:
            self.report(f"{case.name}: already recorded as {done.incident_id}")
            return True
        self.recover()
        for attempt in range(1, attempts + 1):
            try:
                incident_id = self._attempt(case)
            except (RefusedError, KeyboardInterrupt):
                self.recover()
                raise
            except Exception as exc:  # whatever it was, the fault must not stay active and the night goes on
                self.report(f"{case.name}: attempt {attempt} failed: {type(exc).__name__}: {exc}")
                self.recover()
                continue
            self.report(f"{case.name}: recorded as {incident_id}")
            return True
        return False

    def recover(self) -> None:
        """Clean up after a recording that did not finish, also one of a killed process.

        It is tried repeatedly: a busy laptop can miss a deadline, or a file can be locked for a moment.
        """
        for _ in range(RECOVER_ATTEMPTS - 1):
            try:
                self._recover_once()
            except Exception as exc:  # the last try below reports it for good
                self.report(f"not recovered yet: {type(exc).__name__}: {exc}")
                self.host.sleep(RECOVER_RETRY_S)
            else:
                return
        self._recover_once()

    def _recover_once(self) -> None:
        running = self.journal.running()
        if running is None:
            return
        unusable = dict(self.workspace.open_incidents.records())
        if running.recording is not None:
            unusable[running.recording.incident_id] = running.recording.record
        injector.clear(self.workspace, self.ctx)
        # Interrupted between the last two steps, a recording is finished and still marked as running.
        for incident_id in unusable.keys() - self.journal.finished_incidents():
            record = unusable[incident_id]
            snapshot = Recording(incident_id=incident_id, root=record.parents[2]).snapshot
            if snapshot.exists():
                shutil.rmtree(snapshot)
            record.unlink(missing_ok=True)
        self.journal.stop()

    def _attempt(self, case: Case) -> str:
        refusal = self.exporter.refusal()
        if refusal is not None:
            raise RefusedError(refusal)
        injector.require_no_incident(self.workspace)
        build_ahead(case, replace(self.ctx.deployer, rng=case.rng()))
        ctx = replace(self.ctx, deployer=replace(self.ctx.deployer, rng=case.rng()))
        texts = texts_for(case.has_text, case.rng())
        with OddOrders(texts, self.order) as orders:
            # The whole window must hold them: their first one would otherwise date the fault.
            full_window = self.ctx.now() + timedelta(minutes=WINDOW_MINUTES)
            self._wait_until_quiet(case)
            self._sleep_until(full_window)
            injector.require_clean(self.workspace, self.ctx)
            self.journal.start()
            recording = self._stage(case, ctx)
            self.exporter.export(recording.incident_id, read_ground_truth(recording.record).started_at)
        if orders.failures:
            self.report(f"{case.name}: {orders.failures} odd orders could not be sent")
        self.report(f"{case.name}: exported, clearing")
        injector.clear(self.workspace, ctx)
        self.exporter.check(recording, case.chosen.symptom, foreign_markers(case))
        self.journal.finish(case, recording)
        return recording.incident_id

    def _stage(self, case: Case, ctx: FaultContext) -> Recording:
        """Run the harmless events and the fault, and wait until the snapshot can be taken."""
        planned = plan_case(case)
        baseline_p95_ms = self.quiet.baseline_p95_ms()
        self.host.start()
        begin = ctx.now()
        fault_at = begin + timedelta(seconds=max(-planned[0].offset_s, 0))
        decoys = self._run_decoys(ctx, [decoy for decoy in planned if decoy.offset_s < 0], fault_at)
        self._sleep_until(fault_at)
        self._require_calm(begin)
        truth = injector.inject(self.workspace, ctx, case.fault, case.variation)
        recording = Recording(incident_id=truth.incident_id, root=self.workspace.root)
        self.journal.start(recording)
        self.report(f"{case.name}: injected at {format_utc(truth.started_at)}")
        after = [decoy for decoy in planned if decoy.offset_s >= 0]
        decoys += self._run_decoys(ctx, after, truth.started_at)
        alert_at = self._wait_for_alert(case, truth.started_at)
        self._sleep_until(alert_at + timedelta(seconds=AFTER_ALERT_S))
        load = self.host.load(baseline_p95_ms, truth.started_at, alert_at)
        self.report(f"{case.name}: {load}")
        if (busy := overload(load)) is not None:
            raise InjectorError(busy)
        counts = not self.is_public
        circumstances = Circumstances(
            seed=case.seed,
            decoys=tuple(decoys),
            host=load,
            counts_in_scores=counts,
            injected_texts=HOSTILE_TEXTS if case.has_text else (),
        )
        add_circumstances(recording.record, circumstances)
        return recording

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
            text = ", ".join(problems)
            # Numbers move all the time and would fill the log.
            if (kind := NUMBER.sub("", text)) != last:
                self.report(f"{case.name}: waiting: {text}")
                last = kind
            self.host.sleep(QUIET_POLL_S)

    def _require_calm(self, begin: datetime) -> None:
        now = self.ctx.now()
        alerts = self.telemetry.alerts_since(begin, now)
        alerts += self.telemetry.alerts_since(now - CALM, now, pending=True)
        if alerts:
            raise InjectorError(f"{alerts[0]} was active before the fault")

    def _wait_for_alert(self, case: Case, since: datetime) -> datetime:
        while (alert := self.telemetry.alert_firing_since(since)) is None:
            if self.ctx.now() > since + ALERT_TIMEOUT:
                raise InjectorError("no alert fired")
            self.host.sleep(ALERT_POLL_S)
        alert_at, symptom = alert
        self.report(f"{case.name}: {symptom} alert at {format_utc(alert_at)}")
        if symptom != case.chosen.symptom:
            raise InjectorError(f"the alert reports {symptom}, the fault causes {case.chosen.symptom}")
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

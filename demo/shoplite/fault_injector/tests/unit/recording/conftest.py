"""A shop whose clock moves only while the recorder sleeps."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from fault_injector.constants import Service
from fault_injector.faults.base import FaultContext
from fault_injector.recording.exporter import Exporter
from fault_injector.recording.host import HostMonitor
from fault_injector.recording.journal import Journal
from fault_injector.recording.quiet import QuietCheck
from fault_injector.recording.recorder import Recorder, journal_dir
from fault_injector.recording.telemetry import Telemetry
from tests.unit.conftest import World
from tests.unit.fakes import NOW


@dataclass
class FakeTelemetry:
    """No alert until 90 s after a fault."""

    studio: "Studio"
    noise: list[str] = field(default_factory=list)
    silence_s: float = 0
    is_mute: bool = False
    p95_ms: float = 70

    def longest_silence_s(self, start: datetime, end: datetime) -> float:
        return self.silence_s

    def checkout_p95_ms(self, start: datetime, end: datetime) -> float:
        return self.p95_ms

    def alerts_since(self, start: datetime, end: datetime, *, pending: bool = False) -> list[str]:
        return list(self.noise)

    def alert_firing_since(self, moment: datetime) -> datetime | None:
        alert_at = moment + timedelta(seconds=90)
        return alert_at if self.studio.now >= alert_at and not self.is_mute else None


@dataclass
class FakeExporter:
    """Writes an empty folder as the snapshot."""

    studio: "Studio"
    dirty: str | None = None
    errors: list[BaseException] = field(default_factory=list)
    exported: list[str] = field(default_factory=list)
    foreign: list[str] = field(default_factory=list)

    def path(self, incident_id: str) -> Path:
        return self.studio.world.root / "backend/snapshots" / incident_id

    def dirty_reason(self) -> str | None:
        return self.dirty

    def export(self, incident_id: str, since: datetime) -> None:
        self.path(incident_id).mkdir(parents=True)
        self.exported.append(incident_id)

    def check(self, incident_id: str, record: Path, foreign: Sequence[str]) -> None:
        self.foreign = list(foreign)
        if self.errors:
            raise self.errors.pop(0)

    def discard(self, incident_id: str) -> None:
        Exporter(self.studio.world.root).discard(incident_id)


class Studio:
    """A recorder made of fakes."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.now = NOW
        self.reports: list[str] = []
        self.sleeps = 0
        self.interrupt_after: int | None = None
        self.has_load = True
        self.cpu = 20.0
        for service in Service:
            world.compose.started[service] = NOW - timedelta(hours=1)
        world.compose.next_start = NOW
        clock = lambda: self.now  # noqa: E731 - shared by two dataclasses
        self.ctx: FaultContext = replace(
            world.ctx, now=clock, deployer=replace(world.ctx.deployer, now=clock)
        )
        self.telemetry = FakeTelemetry(self)
        self.exporter = FakeExporter(self)
        self.recorder = self._recorder()

    def _recorder(self) -> Recorder:
        telemetry = cast(Telemetry, self.telemetry)
        load = lambda: "locust" if self.has_load else None  # noqa: E731 - one-line stand-in
        return Recorder(
            workspace=self.world.workspace,
            ctx=self.ctx,
            telemetry=telemetry,
            exporter=cast(Exporter, self.exporter),
            quiet=QuietCheck(self.world.workspace, self.ctx, telemetry, load),
            journal=Journal(journal_dir(self.world.workspace)),
            report=self.reports.append,
            host=HostMonitor(wait=self._sleep, cpu_percent=lambda: self.cpu),
        )

    def _sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.world.compose.next_start = self.now
        self.sleeps += 1
        if self.sleeps == self.interrupt_after:
            raise KeyboardInterrupt

    def assert_clean(self) -> None:
        """Nothing is left of an unfinished recording."""
        assert self.world.workspace.open_incidents.records() == {}
        assert self.world.toxiproxy.toxics == {}
        assert self.world.stack.readiness_problems() == []
        assert self.ctx.breaking.active() == {}

    def unusable(self) -> list[Path]:
        """Return what would have to be thrown away."""
        folder = self.world.root / "backend/snapshots"
        return [*self.world.records(), *(folder.iterdir() if folder.is_dir() else [])]


@pytest.fixture
def studio(shop: World) -> Studio:
    return Studio(shop)

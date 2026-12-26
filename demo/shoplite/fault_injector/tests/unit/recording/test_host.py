from collections.abc import Sequence
from datetime import timedelta

import pytest

from fault_injector.recording.host import HostMonitor, overload
from tests.unit.fakes import NOW


class Laptop:
    """A clock and a CPU that shows one reading per sample."""

    def __init__(self, readings: Sequence[float]) -> None:
        self.now, self.waits, self.readings = NOW, list[float](), iter(readings)
        self.monitor = HostMonitor(self._wait, lambda: next(self.readings), lambda: self.now)

    def _wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)


def test_samples_while_waiting_and_forgets_on_start() -> None:
    laptop = Laptop([99, 99, 0, 10, 20, 60])
    laptop.monitor.sleep(20)
    laptop.monitor.start()
    laptop.monitor.sleep(25)
    assert laptop.waits == [10, 10, 10, 10, 5]
    load = laptop.monitor.load(71.23, fault_at=NOW + timedelta(seconds=30), alert_at=laptop.now)
    assert (load.cpu_mean_percent, load.cpu_fault_to_alert_percent, load.baseline_p95_ms) == (30, 40, 71.2)


@pytest.mark.parametrize(
    ("readings", "expected"),
    [
        ([20.0] * 60, None),
        # A burst disappears in the mean of ten minutes.
        ([20.0] * 40 + [95.0] * 9 + [20.0] * 11, "95.0 % over 90 s"),
        ([20.0] * 10 + [70.0] * 9 + [20.0] * 41, "70.0 % from fault to alert"),
        ([55.0] * 60, "55.0 % on average"),
    ],
)
def test_a_burst_counts_as_much_as_a_busy_night(readings: list[float], expected: str | None) -> None:
    laptop = Laptop([0, *readings])
    laptop.monitor.start()
    laptop.monitor.sleep(600)
    fault_at = NOW + timedelta(seconds=100)
    found = overload(laptop.monitor.load(70, fault_at, fault_at + timedelta(seconds=90)))
    assert found is None if expected is None else expected in str(found)

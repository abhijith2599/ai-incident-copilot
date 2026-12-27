"""How busy this machine is. The shop shares it, and a busy host slows the shop down like a real fault."""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

import psutil

from fault_injector.errors import InjectorError
from fault_injector.ground_truth import HostLoad

SAMPLE_S: Final = 10.0
ROLLING: Final = timedelta(seconds=90)
# Between 50 and 80 % the shop is slower but fails no request; above that it does
# (docs/benchmarks/shoplite-baseline.md). Replacing containers needs some CPU as well.
MAX_MEAN_PERCENT: Final = 50.0
MAX_ROLLING_PERCENT: Final = 75.0
MAX_FAULT_TO_ALERT_PERCENT: Final = 60.0


def _now() -> datetime:
    return datetime.now(UTC)


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


class HostMonitor:
    """Samples the CPU while the recorder waits, which is nearly all the time."""

    def __init__(
        self,
        wait: Callable[[float], None] = time.sleep,
        cpu_percent: Callable[[], float] = psutil.cpu_percent,
        now: Callable[[], datetime] = _now,
    ) -> None:
        """`cpu_percent` returns the mean load since it was called last; all three are replaced in tests."""
        self._wait = wait
        self._cpu_percent = cpu_percent
        self._now = now
        self._samples: list[tuple[datetime, float]] = []

    def start(self) -> None:
        """Forget earlier samples."""
        self._cpu_percent()
        self._samples = []

    def sleep(self, seconds: float) -> None:
        """Wait, with a sample every few seconds."""
        while seconds > 0:
            step = min(seconds, SAMPLE_S)
            self._wait(step)
            self._samples.append((self._now(), self._cpu_percent()))
            seconds -= step

    def load(self, baseline_p95_ms: float, fault_at: datetime, alert_at: datetime) -> HostLoad:
        """Return the load since `start`, on the whole and where it matters most."""
        if not self._samples:
            raise InjectorError("the host load was not measured")
        first = self._samples[0][0]
        ends = [end for end, _ in self._samples if end - first >= ROLLING] or [self._samples[-1][0]]
        rolling = [self._between(end - ROLLING, end) for end in ends]
        return HostLoad(
            cpu_mean_percent=_mean([value for _, value in self._samples]),
            cpu_rolling_max_percent=max(rolling),
            cpu_fault_to_alert_percent=self._between(fault_at, alert_at),
            baseline_p95_ms=round(baseline_p95_ms, 1),
        )

    def _between(self, start: datetime, end: datetime) -> float:
        return _mean([value for moment, value in self._samples if start < moment <= end])


def overload(load: HostLoad) -> str | None:
    """Return why the host was too busy for a usable recording, or None."""
    limits = {
        "on average": (load.cpu_mean_percent, MAX_MEAN_PERCENT),
        "over 90 s": (load.cpu_rolling_max_percent, MAX_ROLLING_PERCENT),
        "from fault to alert": (load.cpu_fault_to_alert_percent, MAX_FAULT_TO_ALERT_PERCENT),
    }
    found = [f"{value} % {name}" for name, (value, limit) in limits.items() if value > limit]
    return f"the host was too busy ({', '.join(found)})" if found else None

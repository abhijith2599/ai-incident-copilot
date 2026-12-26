"""How busy this machine is. The shop shares it, and a busy host slows the shop down like a real fault."""

import time
from collections.abc import Callable
from typing import Final

import psutil

from fault_injector.ground_truth import HostLoad

SAMPLE_S: Final = 10.0


class HostMonitor:
    """Samples the CPU while the recorder waits, which is nearly all the time."""

    def __init__(
        self,
        wait: Callable[[float], None] = time.sleep,
        cpu_percent: Callable[[], float] = psutil.cpu_percent,
    ) -> None:
        """`cpu_percent` returns the mean load since it was called last; both are replaced in tests."""
        self._wait = wait
        self._cpu_percent = cpu_percent
        self._samples: list[float] = []

    def start(self) -> None:
        """Forget earlier samples."""
        self._cpu_percent()
        self._samples = []

    def sleep(self, seconds: float) -> None:
        """Wait, with a sample every few seconds."""
        while seconds > 0:
            step = min(seconds, SAMPLE_S)
            self._wait(step)
            self._samples.append(self._cpu_percent())
            seconds -= step

    def load(self, baseline_p95_ms: float) -> HostLoad:
        """Return the load since `start`."""
        samples = self._samples or [self._cpu_percent()]
        return HostLoad(
            cpu_mean_percent=round(sum(samples) / len(samples), 1),
            cpu_max_percent=round(max(samples), 1),
            baseline_p95_ms=round(baseline_p95_ms, 1),
        )

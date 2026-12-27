"""Writing and checking a snapshot with the backend's own scripts."""

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from fault_injector.constants import GROUND_TRUTH_DIR, SNAPSHOT_DIR
from fault_injector.errors import InjectorError
from fault_injector.incident import format_utc
from fault_injector.processes import run
from fault_injector.recording.journal import Recording

WINDOW_MINUTES: Final = 15
AFTER_ALERT_S: Final = 300
EXPORT_TIMEOUT_S: Final = 1200
CHECK_TIMEOUT_S: Final = 300
GIT_TIMEOUT_S: Final = 15
BYTES_PER_GB: Final = 1024**3
MIN_FREE_GB: Final = 5


@dataclass(frozen=True)
class Exporter:
    """Runs the backend scripts of one checkout."""

    root: Path

    def refusal(self) -> str | None:
        """Return why nothing can be recorded from this checkout, or None."""
        free_gb = min(shutil.disk_usage(path).free for path in (self.root, Path.home())) / BYTES_PER_GB
        if free_gb < MIN_FREE_GB:
            return f"only {free_gb:.1f} GB of disk space are free"
        # New answers are the result of recording, and nobody can commit them during a run.
        paths = ["--", ".", f":!{GROUND_TRUTH_DIR}"]
        command = ["git", "-C", str(self.root), "status", "--porcelain", *paths]
        changes = run(command, os.environ, GIT_TIMEOUT_S).splitlines()
        return f"the checkout has local changes ({changes[0].strip()})" if changes else None

    def export(self, incident_id: str, since: datetime) -> None:
        """Write the snapshot, not before enough time has passed after the alert."""
        window = ["--window-minutes", str(WINDOW_MINUTES), "--wait-after-alert", str(AFTER_ALERT_S)]
        target = ["--incident-id", incident_id, "--out", str(self.root / SNAPSHOT_DIR)]
        self._script(
            "export_snapshot",
            [*target, "--since", format_utc(since), *window, "--require-all"],
            EXPORT_TIMEOUT_S,
        )

    def check(self, recording: Recording, symptom: str, foreign: Sequence[str]) -> None:
        """Check the snapshot against its answer; `foreign` texts belong to other faults.

        Raises:
            InjectorError: a gate failed.
        """
        common = ["--ground-truth", str(recording.record), str(recording.snapshot)]
        self._script("check_snapshot_leakage", common, CHECK_TIMEOUT_S)
        texts = [option for text in foreign for option in ("--foreign", text)]
        self._script("check_recording", ["--symptom", symptom, *texts, *common], CHECK_TIMEOUT_S)

    def _script(self, name: str, options: Sequence[str], timeout_s: float) -> None:
        uv = shutil.which("uv")
        if uv is None:
            raise InjectorError("uv is not on the PATH")
        # The injector's own virtual environment is not the backend's.
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        backend = self.root / "backend"
        command = [uv, "run", "--directory", str(backend), "python", f"scripts/{name}.py", *options]
        run(command, env, timeout_s)

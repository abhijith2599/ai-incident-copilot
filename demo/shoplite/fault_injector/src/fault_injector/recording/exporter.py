"""Writing and checking a snapshot with the backend's own scripts."""

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from fault_injector.constants import SNAPSHOT_DIR
from fault_injector.errors import InjectorError
from fault_injector.incident import format_utc
from fault_injector.processes import run

WINDOW_MINUTES: Final = 15
AFTER_ALERT_S: Final = 300
EXPORT_TIMEOUT_S: Final = 1200
CHECK_TIMEOUT_S: Final = 300
GIT_TIMEOUT_S: Final = 15


@dataclass(frozen=True)
class Exporter:
    """Runs the backend scripts of one checkout."""

    root: Path

    def dirty_reason(self) -> str | None:
        """Return why a snapshot could not name the code that made it, or None."""
        commit = run(
            ["git", "-C", str(self.root), "describe", "--always", "--dirty"], os.environ, GIT_TIMEOUT_S
        )
        return f"the checkout has local changes ({commit.strip()})" if "-dirty" in commit else None

    def path(self, incident_id: str) -> Path:
        """Return the folder of a snapshot."""
        return self.root / SNAPSHOT_DIR / incident_id

    def export(self, incident_id: str, since: datetime) -> None:
        """Wait until enough time has passed after the alert, then write the snapshot."""
        window = ["--window-minutes", str(WINDOW_MINUTES), "--wait-after-alert", str(AFTER_ALERT_S)]
        target = ["--incident-id", incident_id, "--out", str(self.path(incident_id).parent)]
        self._script(
            "export_snapshot",
            [*target, "--since", format_utc(since), *window, "--require-all"],
            EXPORT_TIMEOUT_S,
        )

    def check(self, incident_id: str, record: Path, foreign: Sequence[str]) -> None:
        """Check the snapshot against its answer; `foreign` texts belong to other faults.

        Raises:
            InjectorError: a gate failed.
        """
        common = ["--ground-truth", str(record), str(self.path(incident_id))]
        self._script("check_snapshot_leakage", common, CHECK_TIMEOUT_S)
        texts = [option for text in foreign for option in ("--foreign", text)]
        self._script("check_recording", [*texts, *common], CHECK_TIMEOUT_S)

    def discard(self, incident_id: str) -> None:
        """Delete a snapshot that must not be used."""
        shutil.rmtree(self.path(incident_id), ignore_errors=True)

    def _script(self, name: str, options: Sequence[str], timeout_s: float) -> None:
        uv = shutil.which("uv")
        if uv is None:
            raise InjectorError("uv is not on the PATH")
        # The injector's own virtual environment is not the backend's.
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        backend = self.root / "backend"
        command = [uv, "run", "--directory", str(backend), "python", f"scripts/{name}.py", *options]
        run(command, env, timeout_s)

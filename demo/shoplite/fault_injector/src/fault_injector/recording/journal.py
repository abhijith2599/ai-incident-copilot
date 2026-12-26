"""Which recordings are finished, and which one was running when the process ended."""

import json
from pathlib import Path
from typing import Final

from fault_injector.recording.schedule import Case

RUNNING_NAME: Final = "running"


class Journal:
    """Small files in the injector's private state."""

    def __init__(self, folder: Path) -> None:
        """Use `folder`, which need not exist yet."""
        self._folder = folder

    def finished(self, case: Case) -> str | None:
        """Return the incident id of a finished case."""
        path = self._folder / f"{case.name}.json"
        return str(json.loads(path.read_text(encoding="utf-8"))["incident_id"]) if path.exists() else None

    def finish(self, case: Case, incident_id: str) -> None:
        """Mark a case as done, then forget that it was running."""
        self._write(f"{case.name}.json", {"incident_id": incident_id})
        self.stop()

    def start(self, incident_id: str | None = None) -> None:
        """Remember that a recording runs, and its incident as soon as there is one."""
        self._write(RUNNING_NAME, {"incident_id": incident_id})

    def stop(self) -> None:
        """Forget the running recording."""
        (self._folder / RUNNING_NAME).unlink(missing_ok=True)

    def is_running(self) -> bool:
        """True after a recording that did not end properly."""
        return (self._folder / RUNNING_NAME).exists()

    def running_incident(self) -> str | None:
        """Return the incident of the recording that did not end properly."""
        path = self._folder / RUNNING_NAME
        return json.loads(path.read_text(encoding="utf-8"))["incident_id"] if path.exists() else None

    def _write(self, name: str, content: dict[str, str | None]) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        temporary = self._folder / f"{name}.tmp"
        temporary.write_text(json.dumps(content), encoding="utf-8")
        temporary.replace(self._folder / name)

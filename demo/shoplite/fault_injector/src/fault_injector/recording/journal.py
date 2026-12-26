"""Which recordings are finished, and which one was running when the process ended."""

from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from fault_injector.constants import SNAPSHOT_DIR
from fault_injector.paths import record_path
from fault_injector.recording.schedule import Case

RUNNING_NAME: Final = "running"


class Recording(BaseModel):
    """An incident and the checkout that holds its snapshot and its answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    root: Path

    @property
    def snapshot(self) -> Path:
        """The folder of the snapshot."""
        return self.root / SNAPSHOT_DIR / self.incident_id

    @property
    def record(self) -> Path:
        """The file with the answer."""
        return record_path(self.root, self.incident_id)


class Running(BaseModel):
    """The recording in progress; it has no incident before the fault."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    recording: Recording | None = None


class Journal:
    """Small files in the injector's private state."""

    def __init__(self, folder: Path) -> None:
        """Use `folder`, which need not exist yet."""
        self._folder = folder

    def finished(self, case: Case) -> Recording | None:
        """Return the recording of a finished case, if its snapshot and answer are still there."""
        path = self._folder / f"{case.name}.json"
        if not path.exists():
            return None
        done = Recording.model_validate_json(path.read_text(encoding="utf-8"))
        return done if done.snapshot.is_dir() and done.record.is_file() else None

    def finished_incidents(self) -> set[str]:
        """Return the incident ids of every finished case."""
        texts = [path.read_text(encoding="utf-8") for path in self._folder.glob("*.json")]
        return {Recording.model_validate_json(text).incident_id for text in texts}

    def finish(self, case: Case, recording: Recording) -> None:
        """Mark a case as done, then forget that it was running."""
        self._write(f"{case.name}.json", recording)
        self.stop()

    def start(self, recording: Recording | None = None) -> None:
        """Remember that a recording runs, and its incident as soon as there is one."""
        self._write(RUNNING_NAME, Running(recording=recording))

    def stop(self) -> None:
        """Forget the running recording."""
        (self._folder / RUNNING_NAME).unlink(missing_ok=True)

    def running(self) -> Running | None:
        """Return the recording that did not end properly."""
        path = self._folder / RUNNING_NAME
        return Running.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None

    def _write(self, name: str, content: BaseModel) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        temporary = self._folder / f"{name}.tmp"
        temporary.write_text(content.model_dump_json(), encoding="utf-8")
        temporary.replace(self._folder / name)

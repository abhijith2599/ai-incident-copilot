"""Which incidents are open on this machine, and in which checkout their records are."""

from pathlib import Path


class OpenIncidents:
    """One small file per open incident in the shared state folder; it holds the path of the record."""

    def __init__(self, folder: Path) -> None:
        """Use `folder`, which need not exist yet."""
        self._folder = folder

    def add(self, incident_id: str, record: Path) -> None:
        """Remember an incident."""
        self._folder.mkdir(parents=True, exist_ok=True)
        (self._folder / incident_id).write_text(str(record), encoding="utf-8")

    def remove(self, incident_id: str) -> None:
        """Forget an incident."""
        (self._folder / incident_id).unlink(missing_ok=True)

    def records(self) -> dict[str, Path]:
        """Return the record path of every open incident by id."""
        if not self._folder.is_dir():
            return {}
        files = sorted(path for path in self._folder.iterdir() if path.is_file())
        return {file.name: Path(file.read_text(encoding="utf-8")) for file in files}

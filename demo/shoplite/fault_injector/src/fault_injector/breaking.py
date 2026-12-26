"""Which commits of the release history break a service.

Kept in the injector's private state: in the release history itself, a word or a tag would be a hint.
"""

import json
from pathlib import Path


class BreakingChanges:
    """One small file per breaking commit that is not completely undone, named after the commit id."""

    def __init__(self, folder: Path) -> None:
        """Use `folder`, which need not exist yet."""
        self._folder = folder

    def add(self, sha: str) -> None:
        """Remember a commit; call it before the commit becomes part of the history."""
        self._write(sha, None)

    def mark_undone(self, sha: str, undone_by: str) -> None:
        """Remember the commit that reverses `sha`; services may still have to be redeployed."""
        self._write(sha, undone_by)

    def remove(self, sha: str) -> None:
        """Forget a commit once no service runs it."""
        (self._folder / sha).unlink(missing_ok=True)

    def active(self) -> dict[str, str | None]:
        """Return every remembered commit with the commit that reverses it, if there is one yet."""
        if not self._folder.is_dir():
            return {}
        files = sorted(path for path in self._folder.iterdir() if path.is_file() and not path.suffix)
        return {file.name: json.loads(file.read_text(encoding="utf-8"))["undone_by"] for file in files}

    def _write(self, sha: str, undone_by: str | None) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        temporary = self._folder / f"{sha}.tmp"
        temporary.write_text(json.dumps({"undone_by": undone_by}), encoding="utf-8")
        temporary.replace(self._folder / sha)

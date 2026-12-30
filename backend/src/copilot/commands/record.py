"""`copilot record`: keep a stored run as a file that `copilot replay` can repeat."""

from pathlib import Path
from uuid import UUID

from copilot.commands.messages import CommandMessages, SetupError
from copilot.commands.parts import checked_database
from copilot.commands.replay import replay_recording
from copilot.core.config import Settings
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.recorder import PostgresRecordingStore, write_recording
from copilot.engine.recorder.contracts import Recording
from copilot.engine.recorder.errors import StaleRecordingError


async def record_run(settings: Settings, run_id: UUID, path: Path, *, overwrite: bool = False) -> int:
    """Write the run's request, model answers and report to `path`; return the number of answers.

    Raises:
        SetupError: There is no such run, it has no report, it used live data, a replay does not give its
            report, or `path` cannot be written.
        StaleRecordingError: The stored answers are damaged or hold what looks like a secret.
    """
    _check_place(path, overwrite=overwrite)
    recording = await _load(settings, run_id)
    await _check_replay(settings, recording)
    try:
        write_recording(path, recording)
    except OSError as error:
        reason = error.strerror or type(error).__name__
        raise SetupError(CommandMessages.NOT_WRITTEN.format(reason=reason, file=path)) from None
    return len(recording.calls)


def _check_place(path: Path, *, overwrite: bool) -> None:
    if not path.absolute().parent.is_dir():
        raise SetupError(CommandMessages.NO_FOLDER.format(folder=path.absolute().parent))
    if path.exists() and not overwrite:
        raise SetupError(CommandMessages.FILE_EXISTS.format(file=path))


async def _load(settings: Settings, run_id: UUID) -> Recording:
    async with checked_database(settings) as database:
        store = PostgresRunStore(database.sessions)
        end = await store.load_end(run_id)
        found = await store.load_report(run_id)
        calls = tuple(await PostgresRecordingStore(database.sessions).load(run_id))
    if end is None:
        raise SetupError(CommandMessages.NO_SUCH_RUN.format(run=run_id))
    if found is None or not calls:
        status, stop_code = end
        shown = f"{status} ({stop_code})" if stop_code else status
        raise SetupError(CommandMessages.NOT_USABLE_RUN.format(run=run_id, status=shown))
    run, report = found
    return Recording(run=run.model_dump(mode="json"), report=report.model_dump(mode="json"), calls=calls)


async def _check_replay(settings: Settings, recording: Recording) -> None:
    """A file that fails on its first replay is worth nothing, such as one of a run that ended early."""
    try:
        replayed = await replay_recording(settings, recording)
    except StaleRecordingError as error:
        raise SetupError(CommandMessages.NOT_REPEATABLE.format(reason=error.detail)) from None
    if replayed.differences:
        reason = CommandMessages.OTHER_REPORT.format(difference=replayed.differences[0])
        raise SetupError(CommandMessages.NOT_REPEATABLE.format(reason=reason))

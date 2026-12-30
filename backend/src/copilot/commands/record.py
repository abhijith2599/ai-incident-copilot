"""`copilot record`: keep a stored run as a file that `copilot replay` can repeat."""

from pathlib import Path
from uuid import UUID

from copilot.commands.messages import CommandMessages, SetupError
from copilot.commands.parts import checked_database
from copilot.core.config import Settings
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.mcp_server.contracts import LIVE_SCOPE
from copilot.engine.recorder import PostgresRecordingStore, write_recording
from copilot.engine.recorder.contracts import Recording


async def record_run(settings: Settings, run_id: UUID, path: Path) -> int:
    """Write the run's request, model answers and report to `path`; return the number of answers.

    Raises:
        SetupError: There is no such run, or it cannot be repeated.
        StaleRecordingError: The stored answers are damaged or hold what looks like a secret.
    """
    async with checked_database(settings) as database:
        found = await PostgresRunStore(database.sessions).load_report(run_id)
        calls = tuple(await PostgresRecordingStore(database.sessions).load(run_id))
    if found is None or not calls:
        raise SetupError(CommandMessages.NO_SUCH_RUN.format(run=run_id))
    run, report = found
    if run.scope == LIVE_SCOPE:
        raise SetupError(CommandMessages.LIVE_RUN)
    recording = Recording(run=run.model_dump(mode="json"), report=report.model_dump(mode="json"), calls=calls)
    write_recording(path, recording)
    return len(calls)

"""What the commands say when something is missing, and what to do about it."""

from typing import Final

from copilot.core.errors import AppError
from copilot.core.messages import Message

# A line that begins with four spaces is a command or a path: it is printed as it is, never wrapped.
_START: Final = "docker compose -f infra/compose.yaml --profile core up -d --wait"


class CommandMessages:
    """Codes and texts."""

    SETUP = Message(code="command.setup", text="Something that the command needs is missing.")
    BAD_SETTINGS: Final = "These settings in .env or the environment are not valid: {names}."
    LIVE_OFF: Final = (
        "Model calls are switched off by MODE or ALLOW_LIVE_LLM. Use `copilot replay` for a recorded run."
    )
    NO_ROUTE: Final = "{file} has no usable model for a diagnosis."
    NO_KEY: Final = "No API key for a model. Set {names} in .env."
    NO_SNAPSHOT: Final = (
        "There is no snapshot {incident} in the folder that SNAPSHOT_DIR names:\n    {folder}"
    )
    BAD_SNAPSHOT: Final = "The snapshot {incident} cannot be used: {reason}"
    NO_ALERT: Final = "The snapshot {incident} holds no alert that the agent can read."
    NO_SIGNING_KEY: Final = (
        "{reason}. It signs the token for the tool server. Create it once in backend/, then restart the tool "
        "server:\n    uv run python -m scripts.mint_token --role agent"
    )
    NO_DATABASE: Final = (
        f"The database at {{place}} does not answer. Is Docker running? Start it with:\n    {_START}"
    )
    NO_TABLES: Final = (
        "The database has no tables for runs yet. Create them in backend/:\n    uv run alembic upgrade head"
    )
    NO_TOOLS: Final = (
        "The tool server at {url} cannot be used: it is not running there, or it does not accept the token "
        "signed with {key}. It also refuses the token when the clock of this computer is not the same as the "
        f"server's, so compare them. Start the server with:\n    {_START}"
    )
    NO_OVERVIEW: Final = (
        "No tool had an answer about {incident}, so no model was asked. The tool server may not have this "
        "snapshot: it reads the folder that infra/compose.yaml mounts."
    )
    DEFERRED: Final = "DEFERRED: no diagnosis yet, reason {reason}. {when}"
    RETRY_AT: Final = "Start it again after {at} UTC."
    RETRY_LATER: Final = "Start it again later."
    RETRY_USELESS: Final = "Starting it again will not help before this is fixed."
    NOT_STORED: Final = "The run {run} could not be stored. This report exists only here."
    UNEXPECTED: Final = "The command failed with an unexpected {error}. The log above may say more."
    INTERRUPTED: Final = "Interrupted."
    RUN_INTERRUPTED: Final = (
        "Interrupted. If the run had started, its end is stored: deferred, or its report if that was ready. "
        "An error above would say that this failed."
    )
    STORED: Final = "Run {run} is stored. Keep it as a file with:\n    copilot record {run} FILE"
    NO_SUCH_RUN: Final = "There is no run {run}."
    NOT_USABLE_RUN: Final = (
        "The run {run} cannot be recorded, because it has no report or no model answers. "
        "Its status is {status}."
    )
    LIVE_RUN: Final = "Only a run on a snapshot can be repeated; this one used live data."
    NOT_REPEATABLE: Final = "Not written: a replay of this run does not give its report. {reason}"
    OTHER_REPORT: Final = "First difference: {difference}"
    NO_FOLDER: Final = "There is no folder for the file:\n    {folder}"
    FILE_EXISTS: Final = "The file exists already. Use --overwrite to replace it:\n    {file}"
    NOT_WRITTEN: Final = (
        "The file cannot be written ({reason}). If there was one before, it is unchanged:\n    {file}"
    )
    RECORDED: Final = "A replay gives the same report. Wrote it with {calls} model answers to:\n    {file}"
    SAME: Final = "SAME: the replay gives the recorded report. Model answers used: {calls} of {calls}."
    DIFFERENT: Final = "DIFFERENT: the replay gives another report. If this is intended, record again."


class SetupError(AppError):
    """The command cannot start. `detail` says what is missing and how to get it."""

    message = CommandMessages.SETUP

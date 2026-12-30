"""`copilot run`: diagnose the alert of a recorded incident."""

from copilot.commands.incident import request_for
from copilot.commands.messages import CommandMessages, SetupError
from copilot.commands.parts import OpenChat, gateway_chat, open_parts
from copilot.core.config import Settings
from copilot.core.logging import bind_log_context
from copilot.engine.agent.contracts import RunReport, RunRequest
from copilot.engine.agent.errors import NoOverviewError, ToolAccessError
from copilot.engine.agent.run import run_agent


async def run_incident(
    settings: Settings, incident_id: str, *, pinned: bool, open_chat: OpenChat = gateway_chat
) -> tuple[RunRequest, RunReport]:
    """Run the agent once and store everything. `open_chat` replaces the models in tests.

    Raises:
        SetupError: Something is missing; its text says what.
        AppError: Whatever else stops a run, see `run_agent`.
    """
    run = await request_for(settings, incident_id, pinned=pinned)
    bind_log_context(run_id=str(run.run_id), incident_id=incident_id)
    async with open_parts(settings, run, open_chat) as deps:
        try:
            return run, await run_agent(run, deps)
        except ToolAccessError:
            key = settings.mcp_private_key_file.name
            text = CommandMessages.NO_TOOLS.format(url=settings.mcp_url, key=key)
        except NoOverviewError:
            text = CommandMessages.NO_OVERVIEW.format(incident=incident_id)
    raise SetupError(text)

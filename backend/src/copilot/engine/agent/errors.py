"""How the agent's own parts fail. A failure of a single tool call is a value, `ToolFailure`, not an error."""

from copilot.core.errors import AppError
from copilot.engine.agent.messages import AgentMessages


class ToolAccessError(AppError):
    """No tool call can succeed: the server is unreachable, or refuses the token even after a new one.

    Raised by `EvidenceTools` and `TokenSource`, `from None` and never with the token in it.
    """

    message = AgentMessages.TOOLS_UNREACHABLE

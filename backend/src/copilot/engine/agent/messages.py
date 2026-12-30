"""Messages of the agent's errors."""

from copilot.core.messages import Message


class AgentMessages:
    """Codes and default texts."""

    TOOLS_UNREACHABLE = Message(code="agent.tools_unreachable", text="The tool server cannot be used.")

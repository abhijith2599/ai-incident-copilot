"""Messages of the agent's errors."""

from copilot.core.messages import Message


class AgentMessages:
    """Codes and default texts."""

    TOOLS_UNREACHABLE = Message(code="agent.tools_unreachable", text="The tool server cannot be used.")
    NO_OVERVIEW = Message(
        code="agent.no_overview",
        text="No tool had an answer about the time of the alert, so no model was asked.",
    )
    TIME_USED_UP = Message(code="agent.time_used_up", text="The run took too long and was stopped.")
    ENDED_ELSEWHERE = Message(
        code="agent.run_ended_elsewhere",
        text="Another process has ended this run, or it never started, so nothing more is stored for it.",
    )
    NOT_STORED = Message(
        code="agent.run_not_stored", text="The run is over, but its result could not be stored."
    )

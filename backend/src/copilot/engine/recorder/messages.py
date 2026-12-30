"""Messages of the recorder's errors."""

from copilot.core.messages import Message


class RecorderMessages:
    """Codes and default texts."""

    STALE = Message(
        code="recorder.stale",
        text="The recording does not belong to this version of the agent. Record again.",
    )

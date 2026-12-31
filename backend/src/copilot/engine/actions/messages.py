"""Messages of the errors about actions."""

from copilot.core.messages import Message


class ActionMessages:
    """Codes and default texts."""

    NOT_FOUND = Message(code="action.not_found", text="There is no such action.")
    NOT_OPEN = Message(code="action.not_open", text="This action can no longer be decided.")
    OUTDATED = Message(
        code="action.outdated", text="This is not the action that was shown. Load it again and look at it."
    )
    IMPOSSIBLE = Message(code="action.impossible", text="The shop has nothing that this action could change.")
    COMMAND_FAILED = Message(code="action.command_failed", text="The action was started and failed.")

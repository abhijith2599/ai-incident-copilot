"""What a caller is told when a call does not go through. Neutral on purpose: no name, path or cause."""

from typing import Final

from copilot.core.messages import Message
from copilot.engine.mcp_server.contracts import DecisionCode

REFUSALS: Final[dict[DecisionCode, Message]] = {
    DecisionCode.TOOL_NOT_AVAILABLE: Message(
        code=DecisionCode.TOOL_NOT_AVAILABLE, text="This tool is not available. List the tools to see yours."
    ),
    DecisionCode.INVALID_ARGUMENTS: Message(
        code=DecisionCode.INVALID_ARGUMENTS, text="The arguments do not match the tool's input schema."
    ),
    DecisionCode.SERVICE_NOT_ALLOWED: Message(
        code=DecisionCode.SERVICE_NOT_ALLOWED, text="This service is not available to you."
    ),
    DecisionCode.WINDOW_TOO_LONG: Message(
        code=DecisionCode.WINDOW_TOO_LONG, text="The time window is longer than you may ask for."
    ),
    DecisionCode.RATE_LIMITED: Message(
        code=DecisionCode.RATE_LIMITED, text="Too many calls. Wait before trying again."
    ),
}


class ServerMessages:
    """Answers that do not come from a policy decision."""

    NOT_AUTHENTICATED = Message(code="not_authenticated", text="Authentication required.")
    METHOD_NOT_FOUND = Message(code="method_not_found", text="Method not found.")
    NOT_RECORDED = Message(code="temporarily_unavailable", text="The call could not be processed. Try again.")
    TOOL_FAILED = Message(code="tool_failed", text="The tool failed.")


class SetupMessages:
    """Mistakes in the files the server starts from."""

    KEY_FILE = Message(code="mcp.key_file", text="The signing key files are not usable.")
    POLICY_FILE = Message(code="mcp.policy_file", text="The policy file is not valid.")
    AUDIT_UNREACHABLE = Message(
        code="mcp.audit_unreachable",
        text="The audit table cannot be read. Check the database and run `alembic upgrade head`.",
    )

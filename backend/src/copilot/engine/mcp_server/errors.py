"""Errors that stop the server, or the token command, before any call is served."""

from copilot.core.errors import AppError
from copilot.engine.mcp_server.messages import SetupMessages


class KeyFileError(AppError):
    """A key file is missing, malformed, or of the wrong kind."""

    message = SetupMessages.KEY_FILE


class PolicyFileError(AppError):
    """The policy file cannot be read or contains a mistake."""

    message = SetupMessages.POLICY_FILE


class AuditUnreachableError(AppError):
    """The audit table cannot be read at start, so no call could be recorded."""

    message = SetupMessages.AUDIT_UNREACHABLE

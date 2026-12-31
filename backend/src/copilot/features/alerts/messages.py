"""Texts of the webhook's refusals."""

from typing import Final

from copilot.core.messages import Message


class AlertMessages:
    """What the caller is told, never why a token was wrong."""

    NO_TOKEN: Final = "A valid token is needed."  # noqa: S105  no secret
    TOO_LARGE: Final = "The body is too large."
    TOO_SLOW: Final = "The body did not arrive in time."
    NO_EVENTS = Message(code="alerts.no_event_log", text="This server cannot store alerts.")
    CUT_OFF: Final = "The body did not arrive in full."

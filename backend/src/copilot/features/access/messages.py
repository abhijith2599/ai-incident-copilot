"""Messages of the errors about access."""

from copilot.core.messages import Message


class AccessMessages:
    """Codes and default texts."""

    UNAUTHORIZED = Message(
        code="access.unauthorized", text="A valid token is needed, as `Authorization: Bearer <token>`."
    )
    ROLE = Message(code="access.forbidden_role", text="This token may only read.")
    TOO_MANY_FAILURES = Message(
        code="access.too_many_failures", text="Too many failed logins. Wait a minute."
    )
    TOO_MANY_STREAMS = Message(
        code="access.too_many_streams", text="This token has too many open event streams."
    )

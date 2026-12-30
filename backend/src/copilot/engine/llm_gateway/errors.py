"""How a model call fails. Whoever calls a model handles these three and no other.

Raise them `from None` and never put a library's exception, a header, a key or a raw error body into them:
an HTTP exception keeps its request, and the request keeps the key.
"""

from datetime import datetime
from enum import StrEnum

from copilot.core.errors import AppError
from copilot.engine.llm_gateway.messages import LlmMessages


class DeferReason(StrEnum):
    """Why no model answered. Stable and safe to store and show."""

    DAY_LIMIT = "day_limit"
    ATTEMPTS_USED_UP = "attempts_used_up"  # overload, timeouts or minute limits until the cap was reached
    LIMITS_UNKNOWN = "limits_unknown"
    QUOTA_STORE_UNAVAILABLE = "quota_store_unavailable"
    REQUEST_TOO_LARGE = "request_too_large"
    REQUEST_REFUSED = "request_refused"  # such as 400, 401 or 403: trying again cannot help
    KEY_MISSING = "key_missing"
    OTHER_MODEL_SERVED = "other_model_served"


class LlmDeferredError(AppError):
    """No model of the route answered. The run stops as `deferred` and is started again from the beginning.

    Raised by a `ChatClient`.
    """

    message = LlmMessages.DEFERRED

    def __init__(self, reason: DeferReason, *, retry_at: datetime | None = None) -> None:
        """Create the error; `retry_at` says when the limit is free again, if that is known."""
        self.reason = reason
        self.retry_at = retry_at
        super().__init__(f"{self.message.text} Reason: {reason.value}.")


class AnswerCutOffError(AppError):
    """The answer is empty or stopped at the output limit. It is never repaired, a repair would be cut too.

    Raised by `StructuredLlm`, not by a `ChatClient`: the recording must hold such an answer as well.
    """

    message = LlmMessages.CUT_OFF


class InvalidAnswerError(AppError):
    """The answer failed parsing or the caller's check, and so did the one repair.

    Raised by `StructuredLlm`.
    """

    message = LlmMessages.INVALID_ANSWER

    def __init__(self, problems: list[str]) -> None:
        """Create the error; `problems` are our own texts of the last attempt. They may quote the model."""
        self.problems = tuple(problems)
        super().__init__()

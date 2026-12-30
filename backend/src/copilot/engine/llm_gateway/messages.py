"""Messages of the errors a model call can end with."""

from copilot.core.messages import Message


class LlmMessages:
    """Codes and default texts; none of them quotes a provider."""

    DEFERRED = Message(code="llm.deferred", text="No model could answer now. Start the run again later.")
    CUT_OFF = Message(code="llm.cut_off", text="The model's answer is empty or was cut off.")
    INVALID_ANSWER = Message(
        code="llm.invalid_answer", text="The model's answer does not have the required form."
    )

"""Messages of the recorder's errors."""

from typing import Final

from copilot.core.messages import Message


class RecorderMessages:
    """Codes and default texts, and what a replay says about the place where it failed."""

    STALE = Message(
        code="recorder.stale",
        text="The recording cannot be used.",
    )
    IF_INTENDED: Final = "If the change is intended, record again."
    NOT_STORABLE: Final = "the call cannot be stored: its run is unknown or has this number already"
    NOT_ONE_RUN: Final = "A recording holds every call once, all of one run."
    NO_ANSWER: Final = "It has no answer for {call}."
    OTHER_REQUEST: Final = "The request of {call} changed: {difference}"
    ASKED_TWICE: Final = "{call} was asked for twice."
    UNUSED: Final = "These recorded calls were not asked for: {calls}."
    OTHER_SETTINGS: Final = "models.yaml has other settings for the model {model}."
    OTHER_ROUTE: Final = "In models.yaml, {model} is no longer the first model of the route {tier}."
    OTHER_FIELDS: Final = "it differs in: {names}."
    NEW_MESSAGE: Final = "message {number} ({role}) is new."
    MISSING_MESSAGE: Final = "message {number} ({role}) is missing."
    OTHER_ROLE: Final = "message {number} changed its role from {old} to {new}."
    OTHER_LINE: Final = "message {number} ({role}), line {line}: recorded {was}, asked {now}."
    HIDDEN_ONLY: Final = "message {number} ({role}) differs only in a hidden value."
    NO_LINE: Final = "no line"
    UNREADABLE: Final = "The file cannot be read."
    NOT_JSON: Final = "The file is not JSON."
    TOO_LARGE: Final = "The file is larger than {limit} bytes."
    WOULD_CHANGE: Final = "Its content would not survive the file unchanged."
    LOOKS_PRIVATE: Final = "It holds what looks like a secret at {place}; it is not written."
    INVALID: Final = "At {place}: {reason}"

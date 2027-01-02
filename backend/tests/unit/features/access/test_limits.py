"""Failed logins and open streams are counted per process."""

import pytest

from copilot.features.access.constants import FAILED_LOGIN_WINDOW, MAX_FAILED_LOGINS, MAX_STREAMS_PER_TOKEN
from copilot.features.access.errors import TooManyFailedLoginsError, TooManyStreamsError
from copilot.features.access.limits import FailedLogins, StreamSlots


def test_failed_logins_are_capped_within_the_window() -> None:
    now = [0.0]
    failed = FailedLogins(lambda: now[0])
    for _ in range(MAX_FAILED_LOGINS):
        failed.record()
    with pytest.raises(TooManyFailedLoginsError):
        failed.record()

    now[0] = FAILED_LOGIN_WINDOW.total_seconds()
    failed.record()


def test_a_slot_is_given_back_also_after_an_error() -> None:
    slots = StreamSlots()
    for _ in range(MAX_STREAMS_PER_TOKEN + 1):
        with pytest.raises(LookupError), slots.hold("a"):
            raise LookupError

    held = [slots.hold("a") for _ in range(MAX_STREAMS_PER_TOKEN)]
    for slot in held:
        slot.__enter__()
    with pytest.raises(TooManyStreamsError), slots.hold("a"):
        pass
    with slots.hold("b"):
        pass

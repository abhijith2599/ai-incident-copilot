"""Cursors come back from the caller, who may send anything."""

import base64
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from copilot.common.pagination import decode_cursor, encode_cursor
from copilot.core.errors import RequestInvalidError


def test_a_cursor_survives_the_way_there_and_back() -> None:
    place = datetime(2027, 1, 2, 10, 30, tzinfo=UTC), uuid4()

    assert decode_cursor(encode_cursor(*place)) == place


@pytest.mark.parametrize(
    "moment", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "2027-01-02T10:30:00", "yesterday"]
)
def test_a_time_that_the_database_cannot_take_is_refused(moment: str) -> None:
    cursor = base64.urlsafe_b64encode(f"{moment}|{uuid4()}".encode()).decode()

    with pytest.raises(RequestInvalidError):
        decode_cursor(cursor)

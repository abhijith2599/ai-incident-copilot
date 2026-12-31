"""One shape for every list, continued by an opaque cursor."""

import base64
import binascii
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from copilot.core.errors import RequestInvalidError

_SEPARATOR = "|"


class Page[Item](BaseModel):
    """A part of a list. `next_cursor` is None at its end."""

    items: list[Item]
    total: int
    next_cursor: str | None


def encode_cursor(moment: datetime, row_id: UUID) -> str:
    """Where the next page starts, for a list that is ordered by time and id."""
    text = f"{moment.isoformat()}{_SEPARATOR}{row_id}"
    return base64.urlsafe_b64encode(text.encode("ascii")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    """The reverse of `encode_cursor`.

    Raises:
        RequestInvalidError: It is not one of our cursors.
    """
    try:
        text = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("ascii")
        moment, _, row_id = text.partition(_SEPARATOR)
        found = datetime.fromisoformat(moment), UUID(row_id)
    except (UnicodeError, ValueError, binascii.Error):
        raise RequestInvalidError("The cursor is not valid.") from None
    if found[0].tzinfo is None:
        raise RequestInvalidError("The cursor is not valid.")
    return found

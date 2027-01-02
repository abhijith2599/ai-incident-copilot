"""The list of incidents, newest first."""

from copilot.common.pagination import Page, decode_cursor, encode_cursor
from copilot.core.db import Database, transaction
from copilot.engine.incidents import IncidentStatus
from copilot.features.incidents import repository, views
from copilot.features.incidents.schemas import IncidentSummary


async def list_incidents(
    database: Database, *, status: IncidentStatus | None, cursor: str | None, limit: int
) -> Page[IncidentSummary]:
    """One page.

    Raises:
        RequestInvalidError: The cursor is not one of ours.
    """
    after = None if cursor is None else decode_cursor(cursor)
    async with transaction(database.sessions) as session:
        # One more than asked tells whether there is a next page.
        rows, total = await repository.list_incidents(session, status, after, limit + 1)
        items = [views.summary_of(row) for row in rows[:limit]]
    more = len(rows) > limit
    next_cursor = encode_cursor(items[-1].opened_at, items[-1].id) if more else None
    return Page(items=items, total=total, next_cursor=next_cursor)

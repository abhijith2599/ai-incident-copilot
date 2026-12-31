"""Rows that the api reads and its writers make."""

from uuid import UUID, uuid4

from sqlalchemy import insert

from copilot.core.db import Database, transaction
from copilot.engine.incidents.models import IncidentRow


async def add_incident(owner: Database, service: str = "gateway") -> UUID:
    incident_id = uuid4()
    async with transaction(owner.sessions) as session:
        await session.execute(insert(IncidentRow).values(id=incident_id, service=service, status="open"))
    return incident_id

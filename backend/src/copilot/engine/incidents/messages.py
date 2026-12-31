"""Messages of the errors about incidents and jobs."""

from copilot.core.messages import Message


class IncidentMessages:
    """Codes and default texts."""

    NOT_FOUND = Message(code="incident.not_found", text="There is no such incident.")
    LEASE_LOST = Message(
        code="job.lease_lost", text="The job belongs to another worker now, so nothing more is stored."
    )

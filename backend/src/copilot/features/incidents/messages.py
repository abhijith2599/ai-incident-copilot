"""Messages of the errors about runs that a person asks for or cancels."""

from copilot.core.messages import Message


class RunControlMessages:
    """Codes and default texts."""

    INCIDENT_CLOSED = Message(code="incident.closed", text="The incident is closed; it gets no new run.")
    ALREADY_ACTIVE = Message(code="run.already_active", text="A run is waiting or going on already.")
    UNAVAILABLE = Message(code="run.requests_unavailable", text="This server cannot queue runs.")
    JOB_NOT_FOUND = Message(code="job.not_found", text="There is no such run or job.")
    JOB_NOT_ACTIVE = Message(code="job.not_active", text="The run has ended already.")

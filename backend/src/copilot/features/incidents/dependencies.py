"""What the routes of incidents need from the app."""

from typing import Annotated

from fastapi import Depends, Request

from copilot.engine.incidents.signals import EventSignals
from copilot.features.incidents.errors import RunRequestsUnavailableError
from copilot.features.incidents.services import JobQueueFactory


def get_event_signals(request: Request) -> EventSignals:
    """The one listener of the process."""
    signals: EventSignals = request.app.state.event_signals
    return signals


def get_job_queue(request: Request) -> JobQueueFactory:
    """The queue that the app factory was given."""
    queue: JobQueueFactory | None = request.app.state.job_queue
    if queue is None:
        raise RunRequestsUnavailableError
    return queue


SignalsDep = Annotated[EventSignals, Depends(get_event_signals)]
JobQueueDep = Annotated[JobQueueFactory, Depends(get_job_queue)]

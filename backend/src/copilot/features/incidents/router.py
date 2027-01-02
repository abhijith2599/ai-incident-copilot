"""Incidents, their events, and asking for or cancelling a run."""

from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse

from copilot.common.database import DatabaseDep
from copilot.common.openapi import problems
from copilot.common.pagination import Page
from copilot.engine.incidents import Event, IncidentStatus
from copilot.features.access import Responder, StreamSlot, Viewer
from copilot.features.incidents import services
from copilot.features.incidents.constants import DEFAULT_PAGE_SIZE, INCIDENTS_TAG, MAX_PAGE_SIZE
from copilot.features.incidents.dependencies import JobQueueDep, SignalsDep
from copilot.features.incidents.schemas import (
    CancelAccepted,
    IncidentDetail,
    IncidentSummary,
    RunRequested,
)

_READ = (HTTPStatus.UNAUTHORIZED, HTTPStatus.UNPROCESSABLE_ENTITY, HTTPStatus.TOO_MANY_REQUESTS)
_CHANGE = (*_READ, HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND, HTTPStatus.CONFLICT)

router = APIRouter(tags=[INCIDENTS_TAG])


class EventStreamResponse(StreamingResponse):
    """Server-sent events. The class also tells the OpenAPI document their media type."""

    media_type = "text/event-stream"


@router.get("/incidents", responses=problems(*_READ))
async def list_incidents(
    token: Viewer,
    database: DatabaseDep,
    status: IncidentStatus | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> Page[IncidentSummary]:
    """Incidents, newest first."""
    return await services.list_incidents(database, status=status, cursor=cursor, limit=limit)


@router.get("/incidents/{incident_id}", responses=problems(*_READ, HTTPStatus.NOT_FOUND))
async def get_incident(incident_id: UUID, token: Viewer, database: DatabaseDep) -> IncidentDetail:
    """One incident. Texts of models, logs and commits in it are untrusted: show them as plain text."""
    return await services.get_incident(database, incident_id)


@router.get(
    "/incidents/{incident_id}/events",
    response_class=EventStreamResponse,
    responses={
        HTTPStatus.OK.value: {
            "model": Event,
            "description": "Server-sent events; `data` is one Event, `id` its number. Comments keep it open.",
        },
        **problems(*_READ, HTTPStatus.NOT_FOUND),
    },
)
async def stream_events(
    incident_id: UUID,
    token: StreamSlot,
    database: DatabaseDep,
    signals: SignalsDep,
    last_event_id: Annotated[int, Header(ge=0, le=2**31 - 1)] = 0,
) -> EventStreamResponse:
    """Every event after `Last-Event-ID`, then the new ones."""
    stream = await services.open_event_stream(database, signals, incident_id, token, after=last_event_id)
    return EventStreamResponse(stream, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post(
    "/incidents/{incident_id}/runs",
    status_code=HTTPStatus.ACCEPTED,
    responses=problems(*_CHANGE, HTTPStatus.SERVICE_UNAVAILABLE),
)
async def request_run(
    incident_id: UUID, token: Responder, database: DatabaseDep, queue: JobQueueDep
) -> RunRequested:
    """Ask for a new run of an open incident."""
    return await services.request_run(database, queue, incident_id, token.name)


@router.post("/runs/{run_id}/cancel", status_code=HTTPStatus.ACCEPTED, responses=problems(*_CHANGE))
async def cancel_run(run_id: UUID, token: Responder, database: DatabaseDep) -> CancelAccepted:
    """Ask the worker to stop this run."""
    return await services.cancel_run(database, run_id, token.name)


@router.post("/jobs/{job_id}/cancel", status_code=HTTPStatus.ACCEPTED, responses=problems(*_CHANGE))
async def cancel_job(job_id: UUID, token: Responder, database: DatabaseDep) -> CancelAccepted:
    """Cancel a job, also one that has no run yet."""
    return await services.cancel_job(database, job_id, token.name)

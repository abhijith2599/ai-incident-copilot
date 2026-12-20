"""Health endpoints: `/healthz` (process is up) and `/readyz` (dependencies are reachable)."""

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from copilot.features.health.constants import HEALTH_TAG
from copilot.features.health.dependencies import get_db_check, get_redis_check
from copilot.features.health.schemas import LivenessResponse, ReadinessResponse
from copilot.features.health.service import HealthCheck, get_readiness

router = APIRouter(tags=[HEALTH_TAG])


@router.get("/healthz")
async def healthz() -> LivenessResponse:
    """Always 200 while the process serves requests."""
    return LivenessResponse(status="ok")


@router.get(
    "/readyz",
    response_model=ReadinessResponse,
    responses={HTTPStatus.SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readyz(
    db: Annotated[HealthCheck, Depends(get_db_check)],
    redis: Annotated[HealthCheck, Depends(get_redis_check)],
) -> ReadinessResponse | JSONResponse:
    """200 when Postgres and Redis answer, otherwise 503 naming the components that are down."""
    readiness = await get_readiness(db, redis)
    if readiness.is_ready:
        return readiness
    return JSONResponse(readiness.model_dump(), status_code=HTTPStatus.SERVICE_UNAVAILABLE)

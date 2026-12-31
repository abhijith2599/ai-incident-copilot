"""Deciding about an action."""

from http import HTTPStatus
from uuid import UUID

from fastapi import APIRouter

from copilot.common.database import DatabaseDep
from copilot.common.openapi import problems
from copilot.engine.actions import Decision
from copilot.features.access import Responder
from copilot.features.actions import service
from copilot.features.actions.schemas import DecisionCreate

router = APIRouter(prefix="/actions", tags=["actions"])


@router.post(
    "/{action_id}/decision",
    responses=problems(
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.FORBIDDEN,
        HTTPStatus.NOT_FOUND,
        HTTPStatus.CONFLICT,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        HTTPStatus.TOO_MANY_REQUESTS,
    ),
)
async def decide_action(
    action_id: UUID, body: DecisionCreate, token: Responder, database: DatabaseDep
) -> Decision:
    """Approve or reject. 409: `action.outdated` for another hash, `action.not_open` when it is too late."""
    return await service.decide_action(database, action_id, body, token.name)

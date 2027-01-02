"""`POST /alerts`, called by Alertmanager (`infra/alertmanager/alertmanager.yml`)."""

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends

from copilot.common.openapi import problems
from copilot.features.alerts.constants import ALERTS_TAG
from copilot.features.alerts.dependencies import get_alert_parts, read_notification
from copilot.features.alerts.schemas import Notification, NotificationRead
from copilot.features.alerts.service import AlertParts, take_notification

router = APIRouter(tags=[ALERTS_TAG])


@router.post(
    "/alerts",
    summary="Take a notification of Alertmanager",
    responses=problems(
        HTTPStatus.BAD_REQUEST,
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.REQUEST_TIMEOUT,
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        HTTPStatus.UNPROCESSABLE_ENTITY,
    ),
)
async def receive_alerts(
    notification: Annotated[Notification, Depends(read_notification)],
    parts: Annotated[AlertParts, Depends(get_alert_parts)],
) -> NotificationRead:
    """Open an incident, or join the open one. Alerts that are not ours are left out, not refused."""
    return await take_notification(parts, notification)

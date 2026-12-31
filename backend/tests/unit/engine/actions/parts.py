"""Ready-made actions and proposals."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from copilot.engine.actions import Action, ActionType, ProposalContent
from copilot.engine.telemetry.health import HealthState, RouteHealth

GOOD, BAD = "a" * 40, "b" * 40
AS_OF = datetime(2026, 12, 1, 10, tzinfo=UTC)
EXPIRES = AS_OF + timedelta(minutes=16)
ACTION_ID = UUID("00000000-0000-4000-8000-00000000000a")
INCIDENT_ID = UUID("00000000-0000-4000-8000-00000000000b")
RUN_ID = UUID("00000000-0000-4000-8000-00000000000c")
Fields = dict[str, Any]

FIELDS: dict[ActionType, Fields] = {
    ActionType.ROLLBACK_SERVICE: {"service": "payments", "from_commit": BAD, "to_commit": GOOD},
    ActionType.RESTORE_SETTING: {"service": "orders", "from_commit": BAD, "setting": "REDIS_URL"},
    ActionType.RESET_CONNECTION: {"address": "payments-upstream:18103"},
    ActionType.RESTART_SERVICE: {"service": "inventory", "from_commit": BAD},
    ActionType.NO_ACTION: {},
}


def action(kind: ActionType = ActionType.ROLLBACK_SERVICE, **changes: Any) -> Action:
    return Action.model_validate({"type": kind, **FIELDS[kind], **changes})


def content(**changes: Any) -> ProposalContent:
    values: Fields = {
        "id": ACTION_ID,
        "incident_id": INCIDENT_ID,
        "run_id": RUN_ID,
        "action": action(),
        "recommended": True,
        "as_of": AS_OF,
        "expires_at": EXPIRES,
        "health": RouteHealth(state=HealthState.UNCLEAR, since=AS_OF, until=EXPIRES),
    }
    return ProposalContent.model_validate(values | changes)

"""Texts of the executor. None names how a network fault is made: the agent's data must not tell either."""

from typing import Final

from copilot.core.messages import Message
from copilot.engine.actions import ActionType, Outcome


class ExecutorMessages:
    """Codes and default texts of the errors, and the lines for the terminal."""

    SHOP_BUSY = Message(code="executor.shop_busy", text="Something else is changing the shop.")
    SHOP_NOT_READY = Message(
        code="executor.shop_not_ready", text="The shop cannot be looked at. Is Docker running?"
    )
    HEALTH_UNKNOWN = Message(
        code="executor.health_unknown",
        text="Prometheus does not say whether the shop is healthy. Is it running?",
    )
    ALREADY_RUNNING = Message(
        code="executor.already_running", text="An executor is already running on this machine."
    )
    LOGIN_MISSING = Message(
        code="executor.login_missing",
        text="The executor has no password for the database. Run scripts/setup_database_logins.py first.",
    )
    STARTED: Final = "The executor is on: approved actions are carried out. Stop it with Ctrl+C."
    STOPPING: Final = "Stopping. An action that has begun is finished first."
    STOPPED: Final = "The executor is off."
    BAD_SETTINGS: Final = "These settings are not valid: {names}"
    UNEXPECTED: Final = "The executor stopped because of an error ({error}). Start it again."
    NOTHING_APPROVED: Final = "No approved action is waiting."
    WOULD_DO: Final = "Would {action}."
    WOULD_REFUSE: Final = "Would not {action}: {reason}."


# What an action does, after "would".
DESCRIPTIONS: Final = {
    ActionType.ROLLBACK_SERVICE: "roll {service} back from {from_commit:.12} to {to_commit:.12}",
    ActionType.RESTORE_SETTING: "set {setting} of {service} back to {restored_value}",
    ActionType.RESET_CONNECTION: "make the connections to {address} normal again",
    ActionType.RESTART_SERVICE: "restart {service}",
}
REASONS: Final = {
    Outcome.REFUSED_STALE: "the service is not the one that was looked at, or it does not run",
    Outcome.REFUSED_RECOVERED: "the shop is healthy already",
    Outcome.REFUSED_IMPOSSIBLE: "the shop has nothing that this action could change",
}

"""How deciding and carrying out an action fail."""

from http import HTTPStatus

from copilot.core.errors import AppError, NotFoundError
from copilot.engine.actions.messages import ActionMessages
from copilot.engine.actions.status import ProposalStatus


class ActionNotFoundError(NotFoundError):
    """No proposal has this id."""

    message = ActionMessages.NOT_FOUND


class ActionNotOpenError(AppError):
    """The proposal was decided, expired or withdrawn, or another option of the run was approved."""

    status = HTTPStatus.CONFLICT
    message = ActionMessages.NOT_OPEN

    def __init__(self, found: ProposalStatus) -> None:
        """Keep what the proposal is instead of open."""
        self.found = found
        super().__init__()


class ActionOutdatedError(AppError):
    """The hash of the request is not the one of the proposal."""

    status = HTTPStatus.CONFLICT
    message = ActionMessages.OUTDATED


class ActionImpossibleError(AppError):
    """Raised by `ShopControl` before any change: no such image, service, commit, setting or address."""

    message = ActionMessages.IMPOSSIBLE


class ActionFailedError(AppError):
    """Raised by `ShopControl.apply` when a command said no. The shop may be changed in part."""

    message = ActionMessages.COMMAND_FAILED

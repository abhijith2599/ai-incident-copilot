"""How the agent's own parts fail. A failure of a single tool call is a value, `ToolFailure`, not an error."""

from uuid import UUID

from copilot.core.errors import AppError
from copilot.engine.agent.contracts import RunReport
from copilot.engine.agent.messages import AgentMessages


class ToolAccessError(AppError):
    """No tool call can succeed: the server is unreachable, or refuses the token even after a new one.

    Raised by `EvidenceTools` and `TokenSource`, `from None` and never with the token in it.
    """

    message = AgentMessages.TOOLS_UNREACHABLE


class NoOverviewError(AppError):
    """Every first call failed or had no data. A model could only guess."""

    message = AgentMessages.NO_OVERVIEW


class RunTimeoutError(AppError):
    """The run used up its time. It is `deferred`, because the next try may be faster."""

    message = AgentMessages.TIME_USED_UP


class RunEndedElsewhereError(AppError):
    """The store has no running run with this id: another process took it for abandoned and ended it."""

    message = AgentMessages.ENDED_ELSEWHERE


class RunNotStoredError(AppError):
    """The diagnosis is there, but the store did not take it. The stored run is not what `report` says."""

    message = AgentMessages.NOT_STORED

    def __init__(self, run_id: UUID, report: RunReport) -> None:
        """Keep the report: it is what the run was for."""
        self.run_id = run_id
        self.report = report
        super().__init__()

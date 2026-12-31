"""Contracts of the agent: its input, its parts and its result.

The graph sees only these protocols. `copilot/agent_cli.py` wires in the real parts, tests wire in others.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from copilot.engine.agent.diagnosis import (
    MAX_HYPOTHESES,
    MAX_WANTED_CHECKS,
    Category,
    Diagnosis,
    Hypothesis,
    RuledOut,
    WantedCheck,
)
from copilot.engine.agent.evidence import (
    SYMPTOM_ERRORS,
    SYMPTOM_LATENCY,
    AlertFacts,
    Compressed,
    Connection,
    DroppedEvidence,
    Evidence,
    EvidenceId,
    ShownEvidence,
    ToolFailure,
    ToolFailureCode,
    ToolRequest,
)
from copilot.engine.agent.report import (
    REPORTED,
    EvidenceLine,
    Impact,
    ProcessStarts,
    RejectedCheck,
    ReportedDeploy,
    RunReport,
    RunStatus,
    RunStop,
)
from copilot.engine.llm_gateway.contracts import Route, StructuredLlm
from copilot.engine.mcp_server.contracts import Scope, ServiceName
from copilot.engine.telemetry.models import UtcDatetime

# Rendered evidence per model call, both rounds together. The first round of the practice incidents needs up
# to 7,335 characters, so a second one can push out details; the text then says what is missing.
MAX_EVIDENCE_CHARS: Final = 8_500
MAX_PARALLEL_CALLS: Final = 3
# Model calls may take 300 s of it, the calls of the tools rarely more than one minute.
MAX_RUN_SECONDS: Final = 480.0

__all__ = [
    "MAX_EVIDENCE_CHARS",
    "MAX_HYPOTHESES",
    "MAX_PARALLEL_CALLS",
    "MAX_RUN_SECONDS",
    "MAX_WANTED_CHECKS",
    "REPORTED",
    "SYMPTOM_ERRORS",
    "SYMPTOM_LATENCY",
    "AgentDeps",
    "AlertFacts",
    "Category",
    "Compressed",
    "Compressor",
    "Connection",
    "Diagnosis",
    "DroppedEvidence",
    "Evidence",
    "EvidenceId",
    "EvidenceLine",
    "EvidenceTools",
    "Hypothesis",
    "Impact",
    "ProcessStarts",
    "RejectedCheck",
    "ReportedDeploy",
    "RuledOut",
    "RunReport",
    "RunRequest",
    "RunStatus",
    "RunStop",
    "RunStore",
    "ShownEvidence",
    "TokenSource",
    "ToolFailure",
    "ToolFailureCode",
    "ToolRequest",
    "WantedCheck",
]


class RunRequest(BaseModel):
    """Everything that decides a run besides its parts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    alert: AlertFacts
    scope: Scope
    as_of: UtcDatetime  # "now" for the agent: the end of the snapshot, or the start of a live run
    pinned: bool  # one model, no failover; the route in `AgentDeps` must agree

    @model_validator(mode="after")
    def _alert_is_not_in_the_future(self) -> Self:
        if self.as_of <= self.alert.starts_at:
            raise ValueError("as_of must be after the start of the alert")
        return self


class EvidenceTools(Protocol):
    """Asks the tool server. One instance belongs to one run and its token.

    Implemented by the MCP client in `engine/agent`; tests use one on the in-process server.
    """

    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        """One result per request, in the order of the requests, at most `MAX_PARALLEL_CALLS` at once.

        `rate_limited` is tried again after a pause. The same question twice gives the same id twice.

        Raises:
            ToolAccessError: No call can succeed. A single failed call is a `ToolFailure` instead.
        """
        ...


class TokenSource(Protocol):
    """The token of one run. The one that mints is `copilot/run_token.py`; the agent never sees the key."""

    def token(self, *, renew: bool = False) -> str:
        """A token that is valid long enough for a call; a new one is minted when the last is nearly over.

        `renew` always mints, for when the server refused the last one. The result is never logged and
        never part of an error or a `repr`.

        Raises:
            ToolAccessError: No token can be minted.
        """
        ...


class Compressor(Protocol):
    """Implemented by the function `compress` in `engine/agent/compression`. Pure: no I/O and no clock."""

    def __call__(
        self, items: Sequence[Evidence | ToolFailure], alert: AlertFacts, max_chars: int
    ) -> Compressed:
        """Render all evidence of the run so far, in request order, in at most `max_chars` characters.

        `text` includes the frame that marks it as data. Foreign text in it is quoted as JSON strings on one
        line. Failed and unavailable calls and dropped items are named in it, so the model knows what it
        does not see. The same input always gives the same text. It never raises for odd evidence: an answer
        that cannot be read is dropped and named.

        Raises:
            ValueError: `max_chars` has no room even for the frame.
        """
        ...


class RunStore(Protocol):
    """Keeps runs and their evidence. Implemented in memory and on Postgres in `engine/agent/store`.

    Every method is committed when it returns.
    """

    async def start(self, request: RunRequest, route: Route) -> None:
        """Store a new run with status `running`.

        Raises:
            ValueError: This run id exists. A run is started again under a new id.
        """
        ...

    async def add_evidence(self, run_id: UUID, items: Sequence[Evidence]) -> None:
        """Append answers in this order. An id that the run already has is skipped, not an error.

        Raises:
            RunEndedElsewhereError: There is no such run, or it has ended.
            ValueError: The database would refuse the text.
        """
        ...

    async def finish(
        self, run_id: UUID, status: RunStatus, *, report: RunReport | None = None, stop: RunStop | None = None
    ) -> None:
        """End the run: with a report for the statuses in `REPORTED`, with `stop` for the other two.

        Raises:
            RunEndedElsewhereError: There is no such run, or it has ended.
            ValueError: The status does not fit to the rest.
        """
        ...


@dataclass(frozen=True, slots=True)
class AgentDeps:
    """The parts of a run, one set per run. A replay swaps only the client below `llm`."""

    llm: StructuredLlm
    tools: EvidenceTools
    compress: Compressor
    store: RunStore
    route: Route
    # Every service that the policy lets the agent ask about. No tool lists them, and the service graph shows
    # databases only by their address.
    services: frozenset[ServiceName]
    max_evidence_chars: int = MAX_EVIDENCE_CHARS
    max_seconds: float = MAX_RUN_SECONDS

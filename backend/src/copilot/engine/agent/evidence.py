"""The alert, the tool calls about it and their answers. Import these from `agent.contracts`."""

from enum import StrEnum
from typing import Annotated, Any, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from copilot.common.hashing import canonical_sha256
from copilot.engine.agent.diagnosis import PlainText
from copilot.engine.mcp_server.contracts import CATALOGUE, EVIDENCE_ID_PATTERN, ServiceName, ToolName
from copilot.engine.telemetry.models import Alert, UtcDatetime

EvidenceId = Annotated[str, StringConstraints(pattern=EVIDENCE_ID_PATTERN)]
# Alert labels come from outside and go into the prompt, so only plain names are taken over.
Label = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
SYMPTOM_ERRORS: Final = "error_rate"
SYMPTOM_LATENCY: Final = "latency"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AlertFacts(_Frozen):
    """The part of an alert that the agent may see. No tool returns alerts, so it is passed in."""

    name: Label
    service: ServiceName
    symptom: Label  # SYMPTOM_ERRORS or SYMPTOM_LATENCY for our own rules; others are possible
    severity: Label
    starts_at: UtcDatetime

    @classmethod
    def of(cls, alert: Alert) -> Self:
        """Take over the known labels; raise `ValidationError` if one is missing or is no plain name."""
        labels = {name: alert.labels.get(name) for name in ("service", "symptom", "severity")}
        return cls.model_validate({"name": alert.name, "starts_at": alert.starts_at, **labels})


class ToolRequest(_Frozen):
    """A valid tool call. `arguments` match the catalogue and are kept in the form the server records."""

    tool: ToolName
    # Any: the shape depends on the tool. Values are JSON; times are ISO 8601 text in UTC.
    arguments: dict[str, Any]
    asked_by_model: bool = False  # such an answer is kept before the planned ones when room is short

    @field_validator("arguments")
    @classmethod
    def _normalise(cls, value: dict[str, Any], info: ValidationInfo) -> dict[str, Any]:
        tool = info.data.get("tool")
        if tool is None:  # its own error is reported already
            return value
        return CATALOGUE[tool].model_validate(value).model_dump(mode="json", exclude_none=True)

    @property
    def fingerprint(self) -> str:
        """Equal for the same question, whoever asks it. Used to refuse repeats."""
        return canonical_sha256([self.tool.value, self.arguments])


class Evidence(_Frozen):
    """An answer. `unavailable` means nobody can tell; the model is told, but cannot cite it."""

    evidence_id: EvidenceId  # from the server's own second text block, never from the text of the answer
    request: ToolRequest
    status: Literal["ok", "unavailable"]
    text: str  # the first text block, unchanged: JSON of the tool's answer. Untrusted.


class ToolFailureCode(StrEnum):
    """Why a call has no answer. Our own words; the server's text is not passed on."""

    REFUSED = "refused"  # by the policy: tool, service, window or arguments
    RATE_LIMITED = "rate_limited"  # still, after the pauses
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    INVALID_ANSWER = "invalid_answer"  # not the two text blocks that the server promises


class ToolFailure(_Frozen):
    """A call without an answer. It takes the place of the evidence, and the run goes on without it."""

    request: ToolRequest
    code: ToolFailureCode


class Connection(_Frozen):
    """`service` calls `address`, such as `db:5432`. The called side does not own the connection."""

    service: str
    address: str


class ShownEvidence(_Frozen):
    """An evidence id that the model really saw, and what its shown lines are about.

    All three are taken from the structure of the answer and never from free text such as a log message. A
    citation counts only for something that is named here. An address without a known caller is left out.
    """

    evidence_id: EvidenceId
    services: frozenset[str] = frozenset()
    connections: frozenset[Connection] = frozenset()
    commits: frozenset[str] = frozenset()
    excerpts: tuple[str, ...] = ()  # its shown lines, the most needed first, for the report


class DroppedEvidence(_Frozen):
    """An item that was left out for lack of room. Its id may still be shown with other items."""

    evidence_id: EvidenceId
    what: PlainText  # a few words for the model and the report


class Compressed(_Frozen):
    """The evidence as the model gets it."""

    text: str
    shown: tuple[ShownEvidence, ...]  # in the order of `text`; only answers with status `ok`
    dropped: tuple[DroppedEvidence, ...]

    @property
    def shown_ids(self) -> frozenset[str]:
        """The only ids that may be cited after this call."""
        return frozenset(item.evidence_id for item in self.shown)

    @model_validator(mode="after")
    def _shows_each_id_once(self) -> Self:
        if len(self.shown_ids) != len(self.shown):
            raise ValueError("an evidence id is listed twice")
        return self


__all__ = [
    "SYMPTOM_ERRORS",
    "SYMPTOM_LATENCY",
    "AlertFacts",
    "Compressed",
    "Connection",
    "DroppedEvidence",
    "Evidence",
    "EvidenceId",
    "Label",
    "ShownEvidence",
    "ToolFailure",
    "ToolFailureCode",
    "ToolRequest",
]

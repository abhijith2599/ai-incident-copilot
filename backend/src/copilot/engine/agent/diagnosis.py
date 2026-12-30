"""What the model answers. This schema is sent to it, so the descriptions are part of the prompt.

No field has a default: strict structured output wants every property, and null where there is nothing.
Limits on sizes are checked here only, because not every provider accepts them in a schema.
"""

from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema, model_validator

from copilot.common.text import plain_text
from copilot.engine.mcp_server.contracts import ToolName

MAX_HYPOTHESES: Final = 3
MAX_WANTED_CHECKS: Final = 4
MAX_CLAIM_CHARS: Final = 500
MAX_RULED_OUT: Final = 10
# A model can repeat hostile log text, so whatever it writes is made harmless before anything else sees it.
PlainText = Annotated[str, AfterValidator(plain_text)]
Sentence = Annotated[PlainText, Field(min_length=1, max_length=MAX_CLAIM_CHARS)]
# Any text parses. A forbidden tool must reach the code that rejects it and notes it in the report; failing
# the whole answer would hide the attempt.
WantedTool = Annotated[
    PlainText, WithJsonSchema({"type": "string", "enum": [tool.value for tool in ToolName]})
]


class Category(StrEnum):
    """What has to be changed to fix the problem, not where it shows."""

    CODE_CHANGE = "code_change"
    CONFIGURATION = "configuration"
    NETWORK = "network"
    FAILING_DEPENDENCY = "failing_dependency"
    CONNECTION_POOL = "connection_pool"
    MEMORY = "memory"
    CPU = "cpu"
    TRAFFIC = "traffic"
    UNKNOWN = "unknown"


class _Answered(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Hypothesis(_Answered):
    """A possible root cause."""

    component: PlainText = Field(
        description="Name of the service, database or cache, never an address. "
        "For a fault on a connection: the caller."
    )
    target: PlainText | None = Field(
        description="The address that the component calls, if the fault is on that connection; else null."
    )
    category: Category
    claim: Sentence = Field(description="The cause in one sentence.")
    evidence_ids: tuple[PlainText, ...] = Field(
        min_length=1, description="Ids of the evidence about this component or address, at least one."
    )
    independent_of_first: bool = Field(
        description="True only for a second fault that exists besides the first hypothesis."
    )


class RuledOut(_Answered):
    """Something that looked suspicious and is not the cause."""

    subject: PlainText = Field(description="The service, address or commit that is ruled out.")
    reason: Sentence = Field(description="Why, in one sentence.")
    evidence_ids: tuple[PlainText, ...] = Field(
        min_length=1, description="Ids of the evidence about this subject, at least one."
    )


class WantedCheck(_Answered):
    """One more tool call that could change the answer. Code decides whether it is made."""

    tool: WantedTool = Field(description="The tool to call.")
    service: PlainText | None = Field(description="The service, for every tool that takes one.")
    start: PlainText | None = Field(description="Start in UTC, ISO 8601; null for the usual window.")
    end: PlainText | None = Field(description="End in UTC, ISO 8601; null for the usual window.")
    trace_id: PlainText | None = Field(description="Only for get_trace.")
    commit: PlainText | None = Field(description="Only for diff.")
    contains: PlainText | None = Field(description="Literal text to look for, only for log_errors.")
    errors_only: bool | None = Field(description="Only for slow_traces.")
    reason: Sentence = Field(description="What the result would decide.")


class Diagnosis(_Answered):
    """The whole answer of one diagnosis call.

    More than `MAX_WANTED_CHECKS` checks are valid: code makes the first ones and reports the rest.
    """

    hypotheses: tuple[Hypothesis, ...] = Field(
        max_length=MAX_HYPOTHESES,
        description="At most 3, the most likely first. Empty if the evidence supports none.",
    )
    ruled_out: tuple[RuledOut, ...] = Field(
        max_length=MAX_RULED_OUT, description="At most 10 suspects that are not the cause."
    )
    wanted_checks: tuple[WantedCheck, ...] = Field(
        description="At most 4 more checks, only if their result could change the answer."
    )
    not_enough_evidence: Sentence | None = Field(
        description="If there are no hypotheses, what is missing, in one sentence; else null."
    )

    @model_validator(mode="after")
    def _explains_an_empty_list(self) -> Self:
        if not self.hypotheses and self.not_enough_evidence is None:
            raise ValueError("without hypotheses, not_enough_evidence must say what is missing")
        return self

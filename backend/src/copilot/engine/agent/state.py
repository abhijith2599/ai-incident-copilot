"""What the nodes of the graph hand to each other."""

import operator
from typing import Annotated, TypedDict

from copilot.engine.agent.contracts import (
    Compressed,
    Diagnosis,
    Evidence,
    RejectedCheck,
    RunReport,
    RunRequest,
    ToolFailure,
    ToolRequest,
)


class RunState(TypedDict):
    """The state of one run. Annotated lists grow, everything else is replaced.

    It holds whole evidence texts, which is fine in memory only: P4's checkpointer must store the ids and load
    the texts from the table `evidence` instead.
    """

    request: RunRequest
    results: Annotated[list[Evidence | ToolFailure], operator.add]
    planned: tuple[ToolRequest, ...]  # for the next `gather`; empty means there is nothing left to ask
    skipped: tuple[str, ...]  # services that there was no room to look at
    round: int  # diagnosis calls so far
    diagnosis: Diagnosis | None  # the last usable one; None: not asked yet, or no answer was usable
    compressed: Compressed | None  # what the model saw when it gave `diagnosis`
    citations_dropped: int  # from `diagnosis`, because they said nothing about their subject
    second_round_problem: str | None  # why `diagnosis` is still the one of the first round
    rejected: Annotated[list[RejectedCheck], operator.add]
    report: RunReport | None


class StateUpdate(TypedDict, total=False):
    """What a node returns."""

    results: list[Evidence | ToolFailure]
    planned: tuple[ToolRequest, ...]
    skipped: tuple[str, ...]
    round: int
    diagnosis: Diagnosis
    compressed: Compressed
    citations_dropped: int
    second_round_problem: str | None
    rejected: list[RejectedCheck]
    report: RunReport

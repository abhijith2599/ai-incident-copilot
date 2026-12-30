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
    round: int  # diagnosis calls so far
    compressed: Compressed | None  # what the model saw in its last call
    diagnosis: Diagnosis | None  # None: not asked yet, or its answer was unusable
    rejected: Annotated[list[RejectedCheck], operator.add]
    report: RunReport | None


class StateUpdate(TypedDict, total=False):
    """What a node returns."""

    results: list[Evidence | ToolFailure]
    planned: tuple[ToolRequest, ...]
    round: int
    compressed: Compressed
    diagnosis: Diagnosis | None
    rejected: list[RejectedCheck]
    report: RunReport

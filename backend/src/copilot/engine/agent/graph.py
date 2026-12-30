"""The order of the steps: triage, gather, diagnose, at most once more gather and diagnose, report."""

from dataclasses import dataclass
from typing import Literal, cast

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from copilot.engine.agent.contracts import AgentDeps, RunReport, RunRequest
from copilot.engine.agent.nodes import diagnose, gather, report, triage
from copilot.engine.agent.nodes.report import build_report
from copilot.engine.agent.state import RunState


@dataclass(slots=True)
class Progress:
    """The last complete state of a run, for when the next step cannot be finished."""

    state: RunState | None = None

    def first_diagnosis(self, problem: str) -> RunReport | None:
        """The report of the round that was finished, and why there is no second one; None if it had none."""
        if self.state is None or self.state["diagnosis"] is None:
            return None
        return build_report({**self.state, "second_round_problem": problem})


async def run_graph(request: RunRequest, deps: AgentDeps, progress: Progress) -> RunReport:
    """Run the graph once. The only place that calls it, because every call has to be kept private."""
    start: RunState = {
        "request": request,
        "results": [],
        "planned": (),
        "skipped": (),
        "round": 0,
        "diagnosis": None,
        "compressed": None,
        "citations_dropped": 0,
        "second_round_problem": None,
        "rejected": [],
        "report": None,
    }
    progress.state = start
    # LangGraph sends every input and output to LangSmith as soon as its environment variables are set.
    with tracing_context(enabled=False):
        steps = _build().compile().astream(start, context=deps, stream_mode="values")
        async for state in steps:
            progress.state = cast(RunState, state)
    result = progress.state["report"]
    if result is None:
        raise RuntimeError("the graph ended without a report")
    return result


def _build() -> StateGraph[RunState, AgentDeps]:
    graph = StateGraph(RunState, context_schema=AgentDeps)
    graph.add_node("triage", triage)
    graph.add_node("gather", gather)
    graph.add_node("diagnose", diagnose)
    graph.add_node("build_report", report)  # a node may not have the name of a state field
    graph.add_edge(START, "triage")
    graph.add_edge("triage", "gather")
    graph.add_edge("gather", "diagnose")
    graph.add_conditional_edges("diagnose", _after_diagnosis)
    graph.add_edge("build_report", END)
    return graph


def _after_diagnosis(state: RunState) -> Literal["gather", "build_report"]:
    return "gather" if state["planned"] else "build_report"

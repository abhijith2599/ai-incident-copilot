"""The order of the steps: triage, gather, diagnose, at most once more gather and diagnose, report."""

from typing import Literal

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from copilot.engine.agent.contracts import AgentDeps, RunReport, RunRequest
from copilot.engine.agent.nodes import diagnose, gather, report, triage
from copilot.engine.agent.state import RunState


async def run_graph(request: RunRequest, deps: AgentDeps) -> RunReport:
    """Run the graph once. The only place that calls it, because every call has to be kept private."""
    start: RunState = {
        "request": request,
        "results": [],
        "planned": (),
        "skipped": (),
        "round": 0,
        "diagnosis": None,
        "compressed": None,
        "second_round_failed": False,
        "rejected": [],
        "report": None,
    }
    # LangGraph sends every input and output to LangSmith as soon as its environment variables are set.
    with tracing_context(enabled=False):
        end = await _build().compile().ainvoke(start, context=deps)
    result: RunReport = end["report"]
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

"""`diagnose`: the only step that asks a model."""

from typing import Final

from langgraph.runtime import Runtime

from copilot.engine.agent.call_plan import grant_checks
from copilot.engine.agent.citations import citation_problems
from copilot.engine.agent.contracts import AgentDeps, Diagnosis
from copilot.engine.agent.prompts.diagnose import diagnosis_messages
from copilot.engine.agent.state import RunState, StateUpdate
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest
from copilot.engine.llm_gateway.errors import AnswerCutOffError, InvalidAnswerError
from copilot.engine.llm_gateway.schemas import strict_json_schema

DIAGNOSE_NODE: Final = "diagnose"
MAX_ROUNDS: Final = 2
CALLS_PER_ROUND: Final = 2  # the diagnosis and its repair
MAX_OUTPUT_TOKENS: Final = 4_000


async def diagnose(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Ask for a diagnosis of all evidence so far, and plan the checks it wants while a round is left."""
    run, deps, finished = state["request"], runtime.context, state["round"]
    compressed = deps.compress(state["results"], run.alert, deps.max_evidence_chars)
    request = ChatRequest(
        route=deps.route,
        messages=diagnosis_messages(run.alert, compressed.text),
        schema_name="diagnosis",
        json_schema=strict_json_schema(Diagnosis),
        max_output_tokens=MAX_OUTPUT_TOKENS,
        temperature=0,
    )
    key = CallKey(run_id=run.run_id, node=DIAGNOSE_NODE, seq=finished * CALLS_PER_ROUND + 1)
    update: StateUpdate = {"round": finished + 1, "compressed": compressed, "diagnosis": None}
    try:
        answer = await deps.llm.ask(key, request, Diagnosis, lambda it: citation_problems(it, compressed))
    except (AnswerCutOffError, InvalidAnswerError):
        return update
    update["diagnosis"] = answer
    if finished + 1 < MAX_ROUNDS:
        asked = [item.request for item in state["results"]]
        update["planned"], update["rejected"] = grant_checks(answer.wanted_checks, run, asked)
    return update

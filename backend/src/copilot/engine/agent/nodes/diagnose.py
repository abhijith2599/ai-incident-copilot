"""`diagnose`: the only step that asks a model."""

from typing import Final

from langgraph.runtime import Runtime

from copilot.core.logging import get_logger
from copilot.engine.agent.checks import grant_checks
from copilot.engine.agent.citations import citation_problems, without_careless_citations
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
log = get_logger(__name__)


async def diagnose(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Ask for a diagnosis of all evidence so far, and plan the checks it wants while a round is left.

    An unusable answer changes nothing, so a diagnosis of the round before stays.
    """
    run, deps, finished = state["request"], runtime.context, state["round"]
    compressed = deps.compress(state["results"], run.alert, deps.max_evidence_chars)
    is_last_round = finished + 1 == MAX_ROUNDS
    request = ChatRequest(
        route=deps.route,
        messages=diagnosis_messages(run, compressed.text, state["skipped"], is_last_round=is_last_round),
        schema_name="diagnosis",
        json_schema=strict_json_schema(Diagnosis),
        max_output_tokens=MAX_OUTPUT_TOKENS,
        temperature=0,
    )
    key = CallKey(run_id=run.run_id, node=DIAGNOSE_NODE, seq=finished * CALLS_PER_ROUND + 1)
    try:
        answer = await deps.llm.ask(key, request, Diagnosis, lambda it: citation_problems(it, compressed))
    except (AnswerCutOffError, InvalidAnswerError) as error:
        log.warning("diagnosis_not_usable", round=finished + 1, reason=error.code)
        return {"round": finished + 1, "second_round_problem": error.code if finished else None}
    cleaned = without_careless_citations(answer, compressed)
    planned, rejected = grant_checks(
        answer.wanted_checks,
        run,
        [item.request for item in state["results"]],
        services=deps.services,
        is_last_round=is_last_round,
    )
    return {
        "round": finished + 1,
        "diagnosis": cleaned.diagnosis,
        "citations_dropped": cleaned.dropped,
        "compressed": compressed,
        "planned": planned,
        "rejected": rejected,
    }

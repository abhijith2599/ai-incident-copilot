# 0002. Agentic workflow with a supervisor loop instead of a single ReAct agent

## Context
The agent investigates an incident by triaging, gathering evidence, diagnosing (looping back for more evidence when
needed), proposing an action, waiting for human approval, and reporting. We can build this as a fixed workflow with
a supervisor loop, or as one ReAct agent that chooses every step itself.

## Decision
Build a LangGraph workflow with a supervisor loop. The model decides inside the steps, not the overall shape.

## Consequences
- More predictable runs and fewer tokens per investigation, which matters on free-tier limits.
- Steps are easy to record, replay and evaluate one by one.
- A ReAct variant is kept as a measured ablation (phase P9), so the choice is tested with numbers, not assumed.

## Status
Accepted

## Date
2026-12-21

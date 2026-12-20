# 0001. Own LLM router instead of LiteLLM

## Context
The project uses only free-tier models: Google AI Studio (Gemini), Groq, NVIDIA NIM and OpenRouter `:free`. All of
them expose an OpenAI-compatible chat endpoint. We need per-provider base URLs and keys, a rate limiter per model,
a quota ledger that follows each provider's reset time, and failover that is on for interactive runs and off for
eval runs. Which model served each call must be recorded.

## Decision
Write a thin OpenAI-compatible client and router ourselves (`copilot.engine.llm_gateway`) instead of adopting
LiteLLM. Limits and capability flags live in `backend/config/models.yaml`.

## Consequences
- Fewer dependencies, and routing rules (tiers, failover, quota deferral) are easy to read and explain.
- We own the code for retries, limits and logging, and must test it.
- Revisit if a provider we need offers only a non-OpenAI-compatible API.

## Status
Accepted

## Date
2026-12-21

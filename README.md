# AI Incident Copilot

[![CI](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml)

An open, measurable reference implementation of an AI SRE agent. It triages production incidents: it gathers
metrics, logs and traces through MCP tools, diagnoses the likely root cause with cited evidence, and proposes a
remediation that a human approves before it runs. The focus is doing this safely and measurably: server-side tool
authorization, injection-resistance measured on agent behaviour, deterministic snapshot replay, and a CI eval gate.

Status: under construction (phase P0, foundations).

## Setup
See the [Windows setup guide](docs/setup-windows.md).

## Numbers
No numbers yet: every number here will come from a run with a manifest.

## Decisions
Architecture decisions are in [docs/adr](docs/adr).

Licensed under the [Apache License 2.0](LICENSE).

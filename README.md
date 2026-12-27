# AI Incident Copilot

[![CI](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml)

**An AI on-call engineer you can check.** When an alert fires, it will gather logs, metrics, traces and deploys
through a locked-down MCP server, name the likely cause with evidence, and propose a fix that a person approves first.

The focus is doing this safely and measurably: permissions enforced on the server, every tool call in an audit
log, injected faults recorded so that a run can be repeated on the same data, and results that will be compared with
simple baselines.

**Status:** the demo shop, the fault injector, the recordings and the MCP tool server work. The agent that uses them is
next, then the approval flow, the web interface and the published evaluation.

## How it fits together
```mermaid
flowchart LR
    subgraph shop["Demo shop under load"]
        G[gateway] --> O[orders] --> P[payments] --> I[inventory]
        G --> I
    end
    F[Fault injector] -.->|breaks one thing| shop
    shop --> T["Prometheus, Loki,<br/>Jaeger, Alertmanager"]
    T -->|live| M
    T -->|recorded| S[(Incident snapshots)] -->|replay| M
    M["MCP server<br/>12 read-only tools"] --> A["AI agent or<br/>any MCP client"]
    M --> D[(Audit log)]
```

## What works today
| Part | What it does |
|---|---|
| Demo shop | Four FastAPI services with Postgres and Redis, constant load, OpenTelemetry logs, metrics and traces |
| Fault injector | Breaks one thing at a time (bad deploy, wrong address, slow network), hidden among harmless deploys and restarts, and records the incident unattended |
| Snapshots | One incident as Parquet and JSON files. The same tools read a snapshot or the live system |
| MCP server | 12 read-only tools with compact answers. Signed tokens, a policy per role, a rate limit and an audit row before any tool runs |

### From an alert to its cause
`backend/scripts/walk_tools.py` follows an alert with these tools and no language model. It shows that the tools give
enough evidence, and it is a baseline for the agent. On the three practice recordings:

| Alert | What the walk finds | Calls |
|---|---|---|
| High error rate | `payments` fails with `KeyError: -1` in `round_amount`, in a file its last deploy changed | 8 |
| High error rate | `inventory` restarted without a deploy, and all 636 calls to `redis-upstream:16380` are refused | 6 |
| High latency | `payments` waits 889 ms (p95) longer than `inventory` works, against 3 ms before; the gateway's own call to `inventory` is unchanged | 10 |

The walk was improved on these recordings, so they never count as evaluation results. Two language models that got only
the alert and the tools also found the faulty part in all six runs and met the full pass criteria in five:
[blind diagnosis](docs/benchmarks/blind-diagnosis.md).

### Any MCP client, with limits
Claude Code with an `external` token on live data: one call is answered, one is refused, and both are in the audit log
(drawn from the log of a real session, question shortened).

![Claude Code asks for latency and gets it, then is refused a service it may not see](docs/images/mcp-client.gif)

## Setup
See the [Windows setup guide](docs/setup-windows.md).

## Numbers
Evaluation results will come from runs with a manifest; there are none yet. Measurements so far:
[fault to snapshot](docs/benchmarks/fault-to-snapshot.md), [blind diagnosis](docs/benchmarks/blind-diagnosis.md),
[demo shop baseline](docs/benchmarks/shoplite-baseline.md),
[memory](docs/benchmarks/ram.md).

## More
- [Threat model](docs/threat-model.md): what the tool server defends against, and what it does not
- [Snapshot format](docs/snapshot-format.md): what a recorded incident contains and how to export one
- [Architecture decisions](docs/adr)

Licensed under the [Apache License 2.0](LICENSE).

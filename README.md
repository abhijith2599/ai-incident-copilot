# AI Incident Copilot

[![CI](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/abhijith2599/ai-incident-copilot/actions/workflows/ci.yml)

**An AI on-call engineer you can check.** Given the alert of a recorded incident, it gathers logs, metrics, traces
and deploys through a locked-down MCP server and names the likely cause with cited evidence. Proposing a fix that a person
approves first is planned.

The focus is doing this safely and measurably: permissions enforced on the server, every tool call in an audit
log, injected faults recorded so that a run can be repeated on the same data, and results that will be compared with
simple baselines.

**Status:** the demo shop, the fault injector, the recordings, the MCP tool server and the agent work; the agent runs
from the command line on recorded incidents. Next come the approval flow, the web interface and the evaluation.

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
    M["MCP server<br/>12 read-only tools"] --> D[(Audit log)]
    M --> C[Any MCP client]
    subgraph agent["Agent"]
        R["triage<br/>(code)"] --> H["gather<br/>(code)"] --> X["diagnose<br/>(model)"] --> Y["report<br/>(code)"]
        X -.->|"more checks, once"| H
    end
    M --> agent
```

## What works today
| Part | What it does |
|---|---|
| Demo shop | Four FastAPI services with Postgres and Redis, constant load, OpenTelemetry logs, metrics and traces |
| Fault injector | Breaks one thing at a time (bad deploy, wrong address, slow network), hidden among harmless deploys and restarts, and records the incident unattended |
| Snapshots | One incident as Parquet and JSON files. The same tools read a snapshot or the live system |
| MCP server | 12 read-only tools with compact answers. Signed tokens, a policy per role, a rate limit and an audit row before any tool runs |
| Agent | From an alert to a ranked cause with cited evidence, on free-tier models. A run on a snapshot can be kept as a file and replayed without a model, if its replay gives the same report |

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

## The agent
Code collects the evidence with a fixed set of tool calls, a model judges it once (it may ask for more checks once), and
code checks the answer and writes the report. A real report on the bad-deploy practice incident, shortened (`...`):

```text
DIAGNOSED: GatewayHighErrorRate on gateway
Alert since 2026-12-27 01:36:50 (all times UTC)
Impact: error_rate 13.3% at 01:39:35, usually 0.0%; changed at about 01:34:50, still going on
[ev_dc0b68bf061f1fa0]

Likely cause, most likely first (it cites the evidence below, that is no proof)
1. payments (code_change): A KeyError caused by a flawed rounding implementation in the newly deployed
   payments commit 6a60ab9e3ee2 causes 500 errors that cascade up to the gateway.
   - ev_99898ac21d24bab2 recent_deploys 00:36:50-01:39:50: 01:35:22 payments commit 6a60ab9e3ee2 "refactor
     payments internals"
   - ev_5092e227465fc380 error_signatures payments 01:31:50-01:39:50: ERROR x105 01:35:30-01:39:48 "KeyError:
     -1" at "shoplite/payments/service.py:23 round_amount" < "shoplite/payments/service.py:65 charge_payment"
   ...

Ruled out by the model
- inventory: The inventory service has no error signatures and its deploy commit 87e6e4ecdde4 is unrelated to
  the payment failures. [ev_99898ac21d24bab2, ev_0f33f61cde6009d3, ev_18d0d398a46656d0]
...

Look at next
   Read the whole change 6a60ab9e3ee2 of payments, and check whether it is what fails.
```

### How it stays checkable
- It may cite only evidence that the model was shown; an unknown id gets the answer refused. A citation shows where a
  claim comes from, not that it is true.
- It can answer "not enough evidence", and it says what it could not look at.
- Every model answer is recorded with its request. CI replays a real run with no network, key or database and fails when
  a request or the report changes ([ADR 0005](docs/adr/0005-replay-below-the-parser.md)).
- The limits of the free models are counted in Postgres before each call, so runs on one machine share them.

The [practice runs](docs/benchmarks/agent-practice-runs.md) list every run, partial results included, and are no success
rate: the tools and prompts were improved on these three incidents.

### Run and replay it
Replay the recorded run, without a key or Docker (PowerShell, from the repository root, after
`uv sync --directory backend`):

```powershell
$env:SNAPSHOT_DIR = "tests/fixtures/snapshots/recorded"
uv run --directory backend copilot replay tests/fixtures/recordings/inc-20261227T010000Z-4e1894.json
Remove-Item Env:SNAPSHOT_DIR
```

A new run with a model needs Docker and a free API key: see [Run the agent](docs/setup-windows.md#6-run-the-agent-optional).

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
- [Threat model](docs/threat-model.md): what the tool server and the agent defend against, and what they do not
- [Snapshot format](docs/snapshot-format.md): what a recorded incident contains and how to export one
- [Architecture decisions](docs/adr)

Licensed under the [Apache License 2.0](LICENSE).

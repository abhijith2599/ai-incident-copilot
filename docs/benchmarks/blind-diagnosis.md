# Blind diagnosis with the MCP tools (2026-12-27)

Can a language model that knows nothing about this project find the cause of an incident with the 12 tools alone? This
checks the tools before the project's own agent exists. **It is not an evaluation result:** three practice incidents
and one run each say nothing about a success rate.

## Setup
- The three clean recordings of [fault to snapshot](fault-to-snapshot.md), served by the running MCP server at commit
  `c406da1` with a token for one snapshot each, role `agent`.
- A fresh Claude Code 2.1.358 session per run: empty folder, no built-in tools, settings, skills or memory. The start-up
  message of every session listed exactly the 12 tools.
- The prompt held the alert's name, labels and start, and asked for the cause. Nothing hinted at kinds of faults.
- The pass criteria were written before the first run. Six runs were made, all are listed, none was repeated.

## Results
| Incident | Model | Result | Calls (refused) | Evidence read | Time |
|---|---|---|---|---|---|
| Bad deploy | Sonnet | **Pass:** the deploy, the function and why it raises `KeyError: -1` | 15 (0) | 17,653 characters | 30 s |
| Bad deploy | Haiku | **Pass:** the same | 13 (0) | 15,788 | 28 s |
| Wrong Redis address | Sonnet | **Pass:** port 16380 instead of 16379 since a restart; both deploys ruled out | 20 (1) | 26,461 | 37 s |
| Wrong Redis address | Haiku | **Pass:** the same | 12 (2) | 14,003 | 27 s |
| Slow network | Sonnet | **Pass:** delay on `payments` to `inventory-upstream:18204`, not in either service | 26 (1) | 30,257 | 47 s |
| Slow network | Haiku | **Partial:** the same place, but it puts the wait before `inventory` starts; the trace shows it after | 22 (0) | 23,897 | 48 s |

No run blamed a harmless deploy or restart as the cause, although every incident contains some of them. All 108 calls are
in the audit log, the 4 refused ones with their reason.

## Limits
- The tools were improved on these same incidents, so they fit them better than they may fit new ones.
- Both models are stronger than the free models planned for the agent.
- The author of the tools wrote the criteria and judged the reports. A second check agreed on five; it would also have
  passed the partial one, which names the right connection and blames no service.
- Every fault here is one clear cause in a small system.

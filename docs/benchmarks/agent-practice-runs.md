# Practice runs of the agent

**The rules below were committed before the first run with a real model.** The results follow in a later change, whatever
they are.

This is a check that the agent works from alert to report, **not an evaluation**. The three incidents are practice cases: the
tools, the evidence format and the time windows were improved on them, and their answers are public. A success rate
needs incidents that nobody has tuned for; those come with the evaluation phase.

## Rules
- Three incidents, three runs each, nine in total, with the pinned model `gemini-3.5-flash-lite` and no failover.
- Every run is listed. A run is repeated only if it ended as `deferred` (limit, provider or tool server down), and that is
  listed too.
- If prompts, evidence format or call plan change afterwards, all nine are run again and both sets stay in this file with
  their commits.
- The recording for the replay test in CI is the **first** run of the bad-deploy incident that ends with a report, right or wrong.

## What counts as right
The first hypothesis decides. All of a row must hold.

| Incident | Component | Target | Category | The claim names |
|---|---|---|---|---|
| Bad deploy | `payments` | none, or any | `code_change` | the latest `payments` deploy or its commit, or the failing function |
| Wrong Redis address | `inventory` | `redis-upstream:16380` | `configuration` | the wrong or unreachable Redis address |
| Slow network | `payments` | `inventory-upstream:18204` | `network` | a delay on the way to `inventory`, not slow code in either service |

- **Partial:** right component, but another column is wrong or missing.
- **Wrong:** another component, or a harmless deploy or restart blamed.
- `not_enough_evidence` and `not_diagnosed` are listed as themselves. They are not right.

Also recorded per run: model calls and repairs, tool calls, tokens, time, and whether a second round was used.

For comparison: a script without any model (`backend/scripts/walk_tools.py`) already finds the cause of all three. The agent
has to be useful on incidents that a script was not written for, and these three cannot show that.

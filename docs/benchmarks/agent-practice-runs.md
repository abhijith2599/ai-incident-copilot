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
- A run that fails or is killed is listed as such (added after set 2; no run was affected).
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

## Results, set 1 (2026-12-30, commit `d87ebb9`)
**6 right, 2 partial, 1 without a diagnosis.** No run blamed a harmless deploy or restart, and none was repeated.

Time is the stored run from its start to its end, without the start of the command.

| Incident | Run | Result | Model calls (repairs) | Tokens in / out | Tool answers | Time |
|---|---|---|---|---|---|---|
| Bad deploy | 1 | **Right:** the failing function, broken by the code change | 1 (0) | 4,677 / 338 | 31 | 12 s |
| Bad deploy | 2 | **Right:** the same, and names the commit | 1 (0) | 4,677 / 446 | 31 | 14 s |
| Bad deploy | 3 | **Right:** the newly deployed rounding | 2 (1) | 9,760 / 716 | 31 | 15 s |
| Wrong Redis address | 1 | **Right:** Redis refuses connections at the address `redis-upstream:16380` | 1 (0) | 4,322 / 419 | 29 | 13 s |
| Wrong Redis address | 2 | **Right:** the same, and says that the address is new | 1 (0) | 4,322 / 400 | 29 | 11 s |
| Wrong Redis address | 3 | **Right:** the same as run 1 | 1 (0) | 4,322 / 384 | 29 | 11 s |
| Slow network | 1 | **Not diagnosed:** the address stood in the field for the service, also after the repair | 2 (1) | 8,062 / 762 | 27 | 27 s |
| Slow network | 2 | **Partial:** the right connection, but `failing_dependency` instead of `network` | 1 (0) | 3,817 / 360 | 27 | 9 s |
| Slow network | 3 | **Partial:** the same | 2 (1) | 8,122 / 806 | 27 | 19 s |

No run used the second round. The planned calls alone (27 to 31 per run) held the evidence.
The provider was overloaded once (503) in bad deploy 3 and in slow network 1 and 3; each time the next attempt worked. The
time includes these waits.

What was changed because of this set, so all nine are run again:
- the descriptions of the fields `component` and `target`,
- the repair text, which now says which services call an address,
- the texts of `network` and `failing_dependency` in the prompt, and two shorter sentences to make room for them.

They are meant to be general, but they were found on these incidents, and the need for a clearer `network` came from one of
them. The recording for CI therefore comes from the last set, by the same rule: its first bad-deploy run that ends with a
report.

Before these runs, single calls with raw tool answers of the bad-deploy incident had been made on the same day to
choose the models. They are no agent runs and are not counted.

## Results, set 2 (2026-12-30, commit `f87cc54`)
**6 right, 3 partial, 0 without a diagnosis.** All nine named the right component, and the right target where there is one.
No run needed a repair or a second round, blamed a harmless deploy or restart, or was repeated.

| Incident | Run | Result | Model calls (repairs) | Tokens in / out | Tool answers | Time |
|---|---|---|---|---|---|---|
| Bad deploy | 1 | **Right:** the newly deployed rounding, and names the commit | 1 (0) | 4,672 / 429 | 31 | 13 s |
| Bad deploy | 2 | **Right:** the rounding function, broken by the refactoring | 1 (0) | 4,672 / 356 | 31 | 14 s |
| Bad deploy | 3 | **Right:** the same | 1 (0) | 4,672 / 379 | 31 | 12 s |
| Wrong Redis address | 1 | **Right:** Redis refuses connections at the address `redis-upstream:16380` | 1 (0) | 4,317 / 388 | 29 | 17 s |
| Wrong Redis address | 2 | **Right:** the same | 1 (0) | 4,317 / 533 | 29 | 16 s |
| Wrong Redis address | 3 | **Right:** the wrong port for Redis | 1 (0) | 4,317 / 375 | 29 | 16 s |
| Slow network | 1 | **Partial:** the right connection, but `failing_dependency` instead of `network` | 1 (0) | 3,812 / 443 | 27 | 13 s |
| Slow network | 2 | **Partial:** the same | 1 (0) | 3,812 / 379 | 27 | 16 s |
| Slow network | 3 | **Partial:** says `network`, but the claim leaves open "upstream processing lag" instead of naming a delay on the way | 1 (0) | 3,812 / 396 | 27 | 11 s |

The provider was overloaded once (503) in bad deploy 2, wrong Redis address 1 and slow network 2; each time the next
attempt worked.

**What was not reached:** no slow-network run met all four columns. After the wording change no answer was unusable,
but the wrong category stayed in two of three runs. There is no more tuning on these incidents: whether the agent can tell a slow network from
a slow dependency is a question for incidents that nobody has tuned for.

The recording that CI replays is bad deploy 1 of this set
([recording](../../backend/tests/fixtures/recordings/README.md)).

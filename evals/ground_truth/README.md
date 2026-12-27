# Answers

One file per incident: what was broken, since when, what fixes it, and which harmless events were placed around it.
Nothing here may reach a copilot container, a snapshot or an agent.

Only `inc-20261227T010000Z-4e1894.json` is committed. Its snapshot is the real recording that CI uses
(`backend/tests/fixtures/snapshots/recorded/`), so everybody can read the answer: **it must never count in a published
score** (`counts_in_scores` is false). The other answers stay on the machine that recorded them. Those of the
two clean recordings listed in `docs/benchmarks/fault-to-snapshot.md` are public too, so they never count either.

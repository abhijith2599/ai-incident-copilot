# 0005. Record model answers below the parser and replay the whole run

## Context
A change to the agent can break it without any error: a parser that drops a field, an evidence renderer that loses a
line, a prompt that was edited in passing. CI has to notice this without a model: free-tier limits are small, answers
vary from call to call, and CI should hold no provider key.

## Decision
The recording keeps the raw text of every model answer, taken below the parser, with its request, hashes of both and the
model's settings from `models.yaml`. A replay runs the real tool server on the committed snapshot, the real graph,
renderers, parser and report code, and takes only the answers from the file. It passes only if every request has the
recorded hash, every recorded answer is used and the whole report equals the recorded one. A miss is a hard error that
shows the first difference; a model is never asked instead. CI runs it in a container without network, keys or database.

A recording is stale when:
- a request differs: the prompt, the answer schema, the call plan, the tools' answers or how they are rendered,
- the calls differ, such as a repair or a second round that was not recorded, or a recorded one that is not asked for,
- the model's settings in `models.yaml` differ,
- the report differs in any value.

`copilot record` writes a new file only if a replay of it gives the same report.

## Alternatives
- **Record the parsed diagnosis.** A broken parser would never be run.
- **Record the HTTP traffic.** Ties the file to each provider's wire format, breaks on changes of the client that do not
  matter here, and holds headers that must be kept out of the repository.
- **A scripted model only.** The tests have one, but it proves nothing about what a real model wrote.
- **Call a model in CI.** Needs a key, spends quota and gives another answer each time.
- **Compare only status and component.** A report could lose its evidence or its warnings unnoticed.

## Consequences
- A broken parser, a changed prompt or call plan, and a broken renderer of any tool this run used fail CI, with no
  quota spent.
- An intended change of any of these needs a new recording, so a key and the stack; the pull request then shows how the
  report changed.
- One recording covers the path of one run. Repairs, a second round, failover, limits and the HTTP client are not in it
  and rely on their own tests.
- A replay says nothing about how good the diagnosis is. The hashes catch accidents, not a file forged on purpose.

## Status
Accepted

## Date
2026-12-30

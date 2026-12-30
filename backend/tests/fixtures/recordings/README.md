# Recorded agent runs

`inc-20261227T010000Z-4e1894.json` is one real run of the agent on the [committed snapshot](../snapshots/recorded) of the same name (the
bad-deploy practice incident): the run request, each raw model answer with its request, and the final report. It was
made on 2026-12-30 at commit `f87cc54` and chosen by the rule written down before the runs: the first bad-deploy run of
the last set that ended with a report
([practice runs](../../../../docs/benchmarks/agent-practice-runs.md)).

CI replays it on every change. A replay runs the real tool server, call plan, evidence renderers, answer parser and
report code, and only takes the model's answers from this file. It fails when a request to the model or the report is
no longer the recorded one. Why: [ADR 0005](../../../../docs/adr/0005-replay-below-the-parser.md).

## Replay it
No key, database or network is needed. From the repository root, in PowerShell:
```powershell
$env:SNAPSHOT_DIR = "tests/fixtures/snapshots/recorded"
uv run --directory backend copilot replay tests/fixtures/recordings/inc-20261227T010000Z-4e1894.json
Remove-Item Env:SNAPSHOT_DIR
```
It prints the report, then `SAME`, and exits with 0.

## Record it again
Only when a change is meant to alter what the model is asked or what the report says: the prompt, the call plan, the
evidence format, the tools' answers, the report, or the model's settings in `models.yaml`. A failing replay says which
line changed. A change that was not meant to do that is a bug; do not record over it.

It needs the running `core` stack and a model key ([setup](../../../../docs/setup-windows.md)). The tool server must
read this snapshot, and `SNAPSHOT_DIR` must name the same folder for the command:
```powershell
docker compose -f infra/compose.yaml --profile core build mcp
$env:MCP_SNAPSHOT_DIR = (Resolve-Path backend/tests/fixtures/snapshots/recorded).Path
docker compose -f infra/compose.yaml --profile core up -d --wait
$env:SNAPSHOT_DIR = $env:MCP_SNAPSHOT_DIR
uv run --directory backend copilot run --snapshot inc-20261227T010000Z-4e1894 --pinned
uv run --directory backend copilot record <run-id> tests/fixtures/recordings/inc-20261227T010000Z-4e1894.json --overwrite
```
`copilot record` writes the file only if a replay of it gives the same report. The pull request then shows how the
report changed. Never edit the file by hand: it holds hashes of every request and answer. Update the date and commit
above.

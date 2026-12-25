# AI Incident Copilot: agent context

Shared context for every coding agent (Claude Code, Codex, Antigravity, ...) working in this repo.

**Read order, every session:**
1. This file.
2. [MEMORY.md](MEMORY.md): the owner's preferences, corrections and decisions. If your tool has its own memory, load
   these entries into it. When you learn something durable, add it to `MEMORY.md` in the same turn.
3. The coding-standards skill ([.agents/skills/coding-standards/SKILL.md](.agents/skills/coding-standards/SKILL.md))
   before writing or reviewing any code.

## What this is
An AI agent that triages production incidents: alert in, evidence gathered through read-only MCP tools, ranked root
cause with cited evidence, a typed remediation action that a human approves, then a postmortem draft. It is an open,
measurable reference implementation: server-side tool authorization, injection resistance measured on agent
behaviour, deterministic snapshot replay, and a CI eval gate.

Design, plans and the full engineering standards live in the owner's private planning workspace
(`D:\Job_Hunt\docs\projects\01-incident-copilot\` on the owner's laptops: `01-design.md`, `02-engineering-standards.md`,
`plan/`). The coding-standards skill in this repo carries the rules agents need; if you have the planning workspace,
read the design and the current phase plan before coding.

## Hard rules
- **Free-tier LLM APIs only:** Gemini (Google AI Studio), Groq, NVIDIA NIM, OpenRouter `:free`. No paid keys, no
  extra projects or accounts to multiply quota.
- **Run modes are exactly** `live`, `snapshot`, `replay`, `demo`. `demo` and `replay` never call live LLMs.
- **`evals/ground_truth/` is never mounted into copilot containers** and never read by agent code paths. An eval the
  agent can pass by reading the answer is a failure.
- **Snapshots carry no answers:** no fault, root cause or label in a snapshot, image or mount. CI enforces it
  (`check_snapshot_leakage.py`, `check_no_ground_truth_mounts.py`, `check_image_contents.py`).
- **Never import `mcp.server.fastmcp`.** MCP Python SDK v2.x renamed it; use `MCPServer` (spec 2026-07-28,
  stateless Streamable HTTP).
- **No free-form execution:** the agent never runs LLM-generated shell, SQL or patches. Actions come from a typed
  catalogue; the approved action's hash must equal the executed action's hash.
- **Secrets only in `.env`** (git-ignored). `.env.example` lists every key with an empty value.
- **Honest numbers:** README and docs numbers come from real, reproducible runs only. Unmeasured values say "pending".
- Gemini quotas reset at midnight Pacific (about 13:30 IST); Google models record `reset_tz: America/Los_Angeles`.
  Every limit in `models.yaml` carries `verified_on` and `source` (`console`, `headers`, `docs`, `third-party`).

## Where the code runs
- Repo at **`D:\code\ai-incident-copilot`** on both Windows laptops (not WSL, not under OneDrive). Python 3.12 via
  `uv`; frontend via Node. The API and frontend run natively on Windows; Postgres and the rest of the infra run in
  Docker (`infra/compose.yaml` profiles).
- Hardware: no GPU; 16 GB (company laptop) and 8 GB (personal laptop). Keep memory use measured.

## Git
- **No attribution of any kind** in commit messages or PR descriptions: no `Co-Authored-By`, no "Generated with ...",
  no AI-tool mentions.
- One branch per feature: `feat/<phase>-<short-name>` (e.g. `feat/p0-settings`), also `fix/`, `chore/`, `docs/`.
  Merge to `main` only through a PR with green CI, squash merge. Never commit to `main` directly.
- Conventional Commits (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`, `ci:`), imperative, subject ≤ 72 chars.
- Small PRs (aim < 400 changed lines excluding generated files); fill in the PR template.

## Agents and skills
`.agents/` is the source of truth. After editing anything in it, run `python tools/sync_agents.py`, which regenerates
`.claude/` (Claude Code) and `.codex/` (Codex). Never edit the generated copies.

| Item | Use |
|---|---|
| `.agents/skills/coding-standards/` | Load before writing code. Backend and frontend rules with examples. |
| `.agents/agents/code-reviewer.md` | Read-only review of a branch or diff before opening a PR. |

- **Claude Code** reads `.claude/skills/` and `.claude/agents/`.
- **Codex** reads `.agents/skills/` and `.codex/agents/*.toml`.
- **Antigravity** reads `.agents/skills/`; it has no subagent files, so follow `.agents/agents/code-reviewer.md` as a
  playbook yourself.

## Layout
```
backend/     FastAPI app (src/copilot: core/, common/, features/<feature>/, engine/, worker/), migrations/, tests/
frontend/    React 19 + TypeScript + Vite + Tailwind + shadcn/ui
demo/        ShopLite demo services, fault injector, load
evals/       cases/, ground_truth/ (never mounted into agent containers), external/
infra/       compose.yaml (+ profiles), collector config
docs/        architecture, threat model, adr/, benchmarks/
tools/       repo tooling (sync_agents.py)
```
Folders appear as the phases that need them ship.

## Common commands (PowerShell or Git Bash, from the repo root)
```
uv sync --directory backend                                  # first time on a laptop: create backend/.venv
uv run --directory backend pre-commit install                # once per clone: pre-commit + commit-msg hooks
uv run --directory backend pytest                            # tests
uv run --directory backend ruff check . ; uv run --directory backend ruff format --check .
uv run --directory backend mypy                              # mypy --strict
uv run --directory backend lint-imports                      # layering contracts
uv run --directory backend python scripts/check_file_size.py # 300-line file / 40-line function caps
uv run --directory backend pre-commit run --all-files        # everything above in one go
```
The `commit-msg` hook rejects non-Conventional subjects and any attribution line (`Co-Authored-By`, "Generated with",
...). Never bypass hooks with `--no-verify`.

## Status
- **2026-12-06:** repository bootstrapped (licence, README, git config); agent tooling added (P0 Task 0).
- **2026-12-06:** backend scaffold (P0 Task 1): uv project in `backend/`, package skeleton, ruff/mypy/import-linter
  rules, file and function size check, commit-message check, pre-commit. Next: P0 Task 2, typed settings.
- **2026-12-20:** typed settings with run modes (Task 2), structured logging, problem+json errors and messages
  (Task 2b), model registry `config/models.yaml` (Task 3), and the provider check CLI with its first run (Task 4).
  Next: Plan A/B decision once the console limits are entered, then P0 Task 5 (API app).
- **2026-12-21:** P0 code complete: Gemini console limits and Plan A (PR #8), ADRs + README + Windows setup guide
  (#9), CI tier (a) with gitleaks (#10), API health/readiness + Alembic + compose `core` (#11). `main` is protected
  (checks `backend (tier a)`, `gitleaks`; linear history). CI needs `actions/checkout@v6` (sha256 repo).
  Open for P0 exit: compose `core` live run and RAM rows on both laptops (Docker Desktop not installed yet).
- **2026-12-26:** P1 done (PRs #13-#29): ShopLite, telemetry stack, alert rules, fault injector, snapshots, leakage
  guards, RCAEval import. All three faults run end to end (`docs/benchmarks/fault-to-snapshot.md`). Open: RAM rows on the
  8 GB laptop. Next: P2 (MCP tool server).

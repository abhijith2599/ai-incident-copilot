# Shared agent memory

Durable preferences, corrections and decisions from the owner (Abhijith) that every agent on either laptop must
know. This file is git-tracked, so it is the one memory all agents and both laptops share.

**Rules for agents**
1. Read this file at the start of every session, right after `AGENTS.md`. If your tool has its own private memory,
   load these entries into it too.
2. When you learn something that should outlive the session (a preference, a correction, a decision, a gotcha),
   add it here **and** in your tool's own memory, in the same turn. Keep entries short; give the reason.
3. Don't duplicate what the code, `AGENTS.md` or the coding-standards skill already says. Link to it instead.
4. If an entry turns out wrong or outdated, fix or delete it; don't leave contradictions.
5. Never put secrets (API keys, tokens, passwords) or personal contact details here. This repo is public.

Format: `- **Topic** (YYYY-MM-DD): fact. *Why:* reason. *Apply:* how.`

## Working style
- **Approve before building** (2026-12-06): for structure, standards and big choices, explain the details first;
  build only after the owner agrees.
- **Verify before changing** (2026-12-06): when the owner relays suggestions (from another AI or a reviewer), check
  each one first, apply only the correct ones, and say which were wrong.
- **Honest numbers** (2026-12-06): no invented metrics anywhere. Eval numbers come from real runs; unmeasured cells
  say "pending". *Why:* the README numbers are the project's main claim.
- **Commit or push only when asked** or when the task includes it.

## Git
- **No attribution, ever** (2026-12-06): no `Co-Authored-By`, no "Generated with ...", no AI-tool mentions in commit
  messages or PR descriptions. Claude Code's `attribution` setting is off in `.claude/settings.json`; other tools must
  follow the rule by hand. *Why:* the owner's standing rule.
- **Branch + PR per feature** (2026-12-06): `feat/<phase>-<short-name>`; squash merge after CI passes. The only direct
  commit to `main` was the bootstrap commit.
- **Repo-local git identity** (2026-12-06): this repo uses a repo-local `user.name`/`user.email` (the owner's personal
  identity). The global git identity on the company laptop belongs to company GitLab; never change it.

## Code quality (approved 2026-12-06)
- Big-tech senior-level standard, enforced by the coding-standards skill, pre-commit, CI and the code-reviewer agent.
- Keep service files small: one use case per module; split `service.py` into `services/` when it grows. Hard cap 300
  lines per `.py`, 250 per `.tsx`.
- Never duplicate an endpoint, service, helper or API client function: search first, extend instead of copying.
- Frontend consistency: every table is `DataTable`, every dropdown `Select`, every panel `Card`, same fonts and sizes
  everywhere (design tokens only).
- Comments explain *why* only. No noise, no commented-out code, no change-log comments, no emojis.
- **Logging** follows a daily-rotating, retention-limited, duplicate-handler-safe design with noisy-library
  suppression (ideas taken from one of the owner's work services), improved with structlog JSON, contextvars and
  redaction. No emojis, `print` or f-string log calls.
- **UI theme:** A "Graphite Signal" dark (default) + B "Clear Ocean" light, user toggle. Tokens are in the
  frontend reference of the coding-standards skill.
- **Observability:** OpenTelemetry to Langfuse Cloud + Jaeger. LangSmith is an optional extra exporter (the owner
  already knows it), switched on by config.

## Environment
- **Where code work happens** (2026-12-06): `D:\code\ai-incident-copilot` on Windows on both laptops. Company laptop:
  Claude Code. Personal laptop: Antigravity or Codex (no Claude Code), which read `AGENTS.md`, this file and `.agents/`.
- **GitHub CLI** (2026-12-06): `gh` is installed and logged in on Windows (company laptop). In Git Bash, write API paths
  without a leading slash (`gh api repos/...`), because Git Bash rewrites `/repos/...` into a Windows path.
- **Gotcha, Windows paths in Python strings** (2026-12-06): use raw strings or forward slashes. `"D:\code\ai-..."`
  turns `\a` into a BEL control character; this once corrupted eight docs.
- **uv** (2026-12-06): installed with `winget install astral-sh.uv` on both laptops. A shell opened before the
  install can't see it; open a new terminal. Where the repo (D:) and the uv cache (C:) are on different drives, set
  the user env var `UV_LINK_MODE=copy` (done on the company laptop) to silence uv's hardlink warning.
- **Ruff formats markdown code blocks** (2026-12-06): `ruff format` also rewrites ```python blocks in `.md` files. The
  root `ruff.toml` keeps them at the repo's 110-column style; after it touches `.agents/`, rerun `tools/sync_agents.py`.

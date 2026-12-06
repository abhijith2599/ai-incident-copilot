---
name: coding-standards
description: The engineering standard for ai-incident-copilot. Load before writing, changing or reviewing any backend (FastAPI/Python) or frontend (React/TypeScript) code, tests, CI or Docker files in this repo. Covers layout, layering, file and function size limits, no-duplicate rules, API and error conventions, config, logging, comments, UI consistency and git.
---
<!-- GENERATED from .agents/ by tools/sync_agents.py. Edit the source there, not this copy. -->

# Coding standards: ai-incident-copilot

The bar: code a senior reviewer at a big-tech company would approve without comments. Tools enforce what they can
(ruff, mypy, import-linter, file-size check, ESLint, Prettier, tsc, CI); the rules below cover the rest.

## Before writing code
1. Read `AGENTS.md` and `MEMORY.md` if you haven't this session.
2. Load the reference for the side you touch: [reference/backend.md](reference/backend.md) and/or
   [reference/frontend.md](reference/frontend.md).
3. **Search before adding.** Look for an existing endpoint, service, helper, hook, component or constant that does
   the job. Extend it; never copy it.
4. Write the failing test first for logic (TDD). Agent behaviour is tested by evals, not string asserts.

## Rules that apply everywhere
- **Small units.** Python function ≤ 40 lines, ≤ 5 params, complexity ≤ 10; `.py` hard cap 300 lines (soft 200);
  `.tsx` ≤ 250 lines. One use case per service module. Split before you hit the cap, not after.
- **One responsibility per function.** Fetching, deciding and formatting are separate functions.
- **No duplicates.** One endpoint per operation, one query hook per endpoint, one shared component per UI pattern.
- **No magic values.** Constants and enums in `constants.py` / `constants/`; user-facing text and error codes in
  `messages.py` / UI text constants.
- **Config from one place.** Backend: `core/config.py` `Settings`; `os.getenv`/`os.environ` are banned elsewhere.
  Frontend: `src/config/`. Secrets only from env.
- **Typed.** `mypy --strict` and TypeScript `strict` pass. No `Any`/`any` without a comment saying why.
- **Errors are explicit.** No bare `except`, no swallowed errors, no silent fallbacks.
- **Comments explain why, never what.** Docstrings on public modules, classes and functions (Google style). Banned:
  commented-out code, change-log or "fixed"/"updated" comments, decorative banners, emojis, `TODO` without an issue
  number, `# type: ignore` / `# noqa` / `eslint-disable` without a rule code and reason.
- **Naming.** Functions are verbs (`get_incident`, `approve_run`), booleans are questions (`is_approved`), files are
  nouns. Python `snake_case`, classes `PascalCase`, constants `UPPER_SNAKE`; TS components `PascalCase.tsx`.

Bad comment / good comment:
```python
# get the incident                                   <- says what; delete it
incident = await repo.get(incident_id)

# Gemini sends no rate-limit headers, so the ledger is the only quota signal.   <- says why; keep it
remaining = ledger.remaining(model_id)
```

## Project hard rules (never break)
- Free-tier LLM APIs only (Gemini AI Studio, Groq, NVIDIA NIM, OpenRouter `:free`).
- Run modes are exactly `live`, `snapshot`, `replay`, `demo`; `demo` and `replay` never call live LLMs.
- `evals/ground_truth/` is never mounted into copilot containers or read by agent code.
- Never import `mcp.server.fastmcp` (use `MCPServer`, MCP Python SDK v2.x).
- No free-form shell/SQL/patch execution; typed actions only; approved hash must equal executed hash.
- Prompts and LLM payloads are never logged (they go to the flight recorder).
- Unit tests never call real LLMs or networks.

## Git
- Branch per feature (`feat/<phase>-<name>`, `fix/…`, `chore/…`, `docs/…`), PR to `main`, squash merge after green CI.
- Conventional Commits, imperative, subject ≤ 72 chars.
- **No attribution of any kind** in commits or PR descriptions (no `Co-Authored-By`, no "Generated with", no AI-tool
  mentions).

## Before opening a PR
1. Backend: `uv run ruff check . && uv run ruff format --check . && uv run mypy . && uv run lint-imports && uv run pytest`.
2. Frontend: `npm run lint && npm run typecheck && npm run test && npm run build`.
3. Run the `code-reviewer` agent (or follow `.agents/agents/code-reviewer.md`) on the branch; fix every blocker and major.
4. Fill in the PR template: what, why, how it was tested.

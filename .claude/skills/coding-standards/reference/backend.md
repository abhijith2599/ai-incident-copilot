# Backend standard (Python 3.12, FastAPI)

## Layout
```
backend/
  pyproject.toml  uv.lock
  src/copilot/
    main.py               create_app(): app factory, routers, middleware, exception handlers
    core/                 config.py constants.py messages.py errors.py db.py security.py logging.py observability.py
    common/               pagination, base schemas, time/hash/id utils (no feature logic)
    features/<feature>/   router.py schemas.py models.py service.py | services/ repository.py
                          dependencies.py constants.py messages.py exceptions.py helpers.py __init__.py
    engine/               AI core, no HTTP: agent/ llm_gateway/ mcp_server/ telemetry/ retrieval/ recorder/ actions/
    worker/main.py        run-queue consumer (same image as the API, different command)
  migrations/             Alembic
  scripts/                provider_check.py, check_file_size.py, check_no_ground_truth_mounts.py
  tests/unit/ integration/ e2e/ contract/     (mirror src/ paths)
```
Create only the files a feature needs; don't add empty modules for symmetry.

## Layers (import-linter enforces)
`router → service → repository → models`

| File | Does | Never |
|---|---|---|
| `router.py` | parse input, call **one** service function, return a schema | business logic, DB access |
| `service.py` / `services/` | business logic; raises domain exceptions | import FastAPI, raise `HTTPException` |
| `repository.py` | all DB queries; returns ORM models or primitives | business decisions |
| `schemas.py` | Pydantic v2 `XCreate`, `XUpdate`, `XRead`, `XFilter` | return ORM objects from routes |
| `models.py` | SQLAlchemy 2.0 typed `Mapped[...]`, async | |

- Features import other features only through their `__init__.py`. `engine/` never imports `features/`.
  `core/` imports nothing from `common/`, `features/` or `engine/`.
- Inject dependencies: `Depends` at the edge, parameters inside. No module-level clients, no work at import time.

```python
# router.py
@router.post(
    "/{run_id}/approve",
    response_model=RunRead,
    status_code=status.HTTP_200_OK,
    summary="Approve the proposed action of a run",
    responses=error_responses(RunNotFoundError, RunNotAwaitingApprovalError),
)
async def approve_run(run_id: UUID, body: ApprovalCreate, session: SessionDep) -> RunRead:
    run = await services.approve_run(session, run_id=run_id, approval=body)
    return RunRead.model_validate(run)
```

## Size and splitting
- Function ≤ 40 lines, ≤ 5 parameters (more → a schema or dataclass), complexity ≤ 10 (ruff `C901`, `PLR0912`,
  `PLR0913`, `PLR0915`). File soft 200 / **hard 300** lines (`scripts/check_file_size.py`, CI fails).
- When `service.py` grows past one use case, it becomes a package:
```
features/runs/services/
  __init__.py        re-exports: from copilot.features.runs.services.create_run import create_run
  create_run.py      one public function + its private _helpers
  approve_run.py
```
- Imports are always absolute (`ban-relative-imports`); features import each other only through
  `copilot.features.<name>` (contract test `tests/contract/test_feature_boundaries.py`).
- Helpers shared inside a feature → `features/<f>/helpers.py`; across features → `common/`.

## No duplicates
- One endpoint per operation. Variants differ by a query parameter or path segment, never by a copied router or
  service.
- `operation_id` = `<feature>_<function>` (custom `generate_unique_id_function`).
- `tests/contract/test_routes_unique.py` fails on a repeated `(method, path)` or `operation_id`.

## API conventions
- Prefix `/api/v1`. Plural nouns (`/incidents/{incident_id}`); actions as sub-resources (`POST /runs/{id}/approve`).
- Success returns the resource schema with the right status (200/201/202/204). Lists return
  `Page[T] = {items, total, next_cursor}`.
- Errors are RFC 9457 `application/problem+json`: `{type, title, status, code, detail, instance}`. One exception
  handler maps `AppError` subclasses to responses; `code` and text come from `messages.py`. `core/errors.py`
  builds the problem body without FastAPI (`problem_for`); the handler itself lives in `main.py`.
- Every input is a schema; no raw `dict` bodies. Webhooks take an idempotency key.

```python
# features/runs/exceptions.py
class RunNotFoundError(AppError):
    status = HTTPStatus.NOT_FOUND
    message = RunMessages.NOT_FOUND


# features/runs/messages.py
class RunMessages:
    NOT_FOUND = Message(code="run_not_found", text="Run not found.")
```

## Constants, messages, config
- No magic strings or numbers. Feature values in `features/<f>/constants.py`, global in `core/constants.py`. Fixed
  choices are `StrEnum`.
- Every user-facing message and error code lives in a `messages.py`, never inline.
- One `Settings` (pydantic-settings) in `core/config.py`, cached by `get_settings()`. Secrets are `SecretStr`.
  `os.getenv` / `os.environ` are banned outside it. New keys go into `.env.example` with an empty value.

Bad / good:
```python
if run.status == "awaiting_approval" and attempts < 3:      # magic string, magic number
if run.status is RunStatus.AWAITING_APPROVAL and attempts < MAX_APPROVAL_ATTEMPTS:
```

## Logging (`core/logging.py`)
- structlog over stdlib logging; library loggers route through it; uvicorn uses the same pipeline.
- Dev: pretty console. Containers: JSON to stdout. Local non-Docker runs: optional `TimedRotatingFileHandler`
  (midnight, retention days from settings).
- contextvars bind `request_id`, `run_id`, `incident_id`, plus OTel `trace_id`/`span_id`.
- A redaction processor masks secrets, tokens and PII keys. Prompts and LLM payloads are never logged.
- Setup is idempotent (no duplicate handlers); noisy library levels come from settings.
- Key-value events only:
```python
log.info("run_started", run_id=str(run.id), mode=settings.mode)  # good
logger.info(f"Run {run.id} started 🚀")  # bad: f-string, emoji
print("run started")  # bad: print
```

## Types, errors, async
- `mypy --strict` passes. `Any` only with a comment saying why.
- Domain exceptions derive from `AppError` (`core/errors.py`) with a `code`. No bare `except`; never swallow.
- All I/O is async; no blocking calls inside `async def` (offload with `asyncio.to_thread` or a worker).
- Timeouts on every outbound call; retries only when the call is idempotent.

## Tests
- pytest + pytest-asyncio. Integration tests use a real Postgres (ParadeDB image) container.
- Coverage ≥ 85 % on `features/*/service*` and `engine/` (CI gate). Names: `test_<behaviour>`.
- Unit tests never call real LLMs or networks; use respx, replay or snapshot fixtures.
- Tests mirror `src/` paths. One behaviour per test; arrange / act / assert, no logic in tests.

## Tooling
uv (deps + lockfile), ruff (lint + format, line length 110), mypy --strict, import-linter, pytest + coverage,
pre-commit, pip-audit. Run everything with `uv run …`.

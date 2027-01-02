# Setup on Windows (native)

The app runs natively on Windows; infrastructure (Postgres, Redis, and so on) runs in Docker Desktop. Clone to a
plain Windows path such as `D:\code\ai-incident-copilot`.

## 1. Install
- Git
- [uv](https://docs.astral.sh/uv/) (manages Python and the backend environment)
- Docker Desktop (WSL 2 backend)
- Node.js, only when working on the frontend

## 2. Limit Docker's memory
Docker Desktop runs in a WSL 2 VM that takes memory from Windows. Cap it in `%UserProfile%\.wslconfig`, then run
`wsl --shutdown` and restart Docker Desktop.

16 GB laptop:
```ini
[wsl2]
memory=10GB
```

8 GB laptop:
```ini
[wsl2]
memory=5GB
swap=4GB
```

Optional: add a Windows Defender exclusion for the repo folder to speed up installs and tests.

## 3. Clone and configure
```powershell
git clone https://github.com/<your-account>/ai-incident-copilot D:\code\ai-incident-copilot
cd D:\code\ai-incident-copilot
copy .env.example .env      # then fill in the keys; .env is git-ignored
```

## 4. Backend and hooks
```powershell
uv sync --directory backend
uv run --directory backend pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## 5. Start the infrastructure
The tool server (`mcp`, port 8100) checks tokens with a key pair that each laptop creates once, before the first
start. The command also prints a token.
```powershell
uv run --directory backend python scripts/mint_token.py --role agent
docker compose -f infra/compose.yaml --profile core up -d --wait postgres
```

A fresh database has one login, its owner. This gives each process a login of its own and the owner a password that
nobody can guess. The API does not start as the owner:
```powershell
uv run --directory backend python scripts/setup_database_logins.py
uv run --directory backend python scripts/create_webhook_token.py
docker compose --env-file .env --env-file data/database-logins/compose.env -f infra/compose.yaml --profile core up -d --build --wait
```
All services should report healthy.
- The second command makes the token with which Alertmanager reports alerts to the API. Without it both run, but every
  notification is refused. If it says that the folder is open to others, Docker made it first: run the line that it
  prints.
- The passwords are in `data/database-logins/`, which git and Docker ignore and other accounts
  of the laptop cannot open. The command prints none.
- From then on, every compose command for `core` needs both `--env-file`; without the second `migrate` stops with a wrong
  password. From `.env` the worker gets `GEMINI_API_KEY` and `GROQ_API_KEY`, and no other container gets a key.
- `copilot run`, `alembic` and the tests find the owner's password by themselves. Remove `DATABASE_URL` from `.env` if
  it is set there.
- Run the command again after `docker compose down -v` or on another volume. It keeps the passwords and sets them again.

## 6. Run the agent (optional)
`copilot run` diagnoses the alert of a recorded incident. It needs:
- the `core` stack of step 5: Postgres with its tables and the tool server,
- the key pair of step 5 (the command signs its token for the tool server with the private key),
- `GEMINI_API_KEY` in `.env` (free tier). With `GROQ_API_KEY` too, a run can move to Groq when Gemini is busy,
- a snapshot that the command (`SNAPSHOT_DIR`) and the tool server (`MCP_SNAPSHOT_DIR`) both read. Without settings
  both use `backend/snapshots`.

With the committed practice incident:
```powershell
$env:MCP_SNAPSHOT_DIR = (Resolve-Path backend/tests/fixtures/snapshots/recorded).Path
$env:SNAPSHOT_DIR = $env:MCP_SNAPSHOT_DIR
docker compose -f infra/compose.yaml --profile core up -d --build --wait
uv run --directory backend copilot run --snapshot inc-20261227T010000Z-4e1894
```
The report goes to the terminal, followed by the run id. `copilot record <run-id> FILE` keeps the run as a file and
`copilot replay FILE` repeats it without a key, database or network
([recordings](../backend/tests/fixtures/recordings/README.md)).

## 7. Start the ShopLite demo (optional)
```powershell
docker compose -f infra/compose.yaml --profile demo up -d --build --wait
curl.exe -s http://127.0.0.1:8101/products/SKU-001
uv run --directory demo/shoplite pytest -m integration -q
docker compose -f infra/compose.yaml --profile demo logs locust --tail 20
docker compose -f infra/compose.yaml --profile demo stop locust
```
The gateway is on port 8101, orders 8102, payments 8103, inventory 8104 and the Toxiproxy API 8474. Use `127.0.0.1`,
not `localhost`, which can stall for seconds on Windows. Locust sends load until you stop it; set `LOCUST_USERS`
(default 5) for more. `core` and `demo` share one compose project, so name the services when you stop or remove them.
Baseline figures: [docs/benchmarks/shoplite-baseline.md](benchmarks/shoplite-baseline.md).

To inject faults, run the injector's `setup` once; see
[demo/shoplite/fault_injector/README.md](../demo/shoplite/fault_injector/README.md). From then on, add
`--env-file data/shoplite-control/demo.env` to the compose commands above. Without it, `up` puts back the default
releases and opens the Toxiproxy API.

`setup` also makes a token for the Toxiproxy API, keeps it in that file and replaces the Toxiproxy container so that
it asks for it; the injector and the executor read it from there. To use your own, set `TOXIPROXY_AUTH_TOKEN` in the
shell of every command, not in `.env`. To call the API by hand then, send `Authorization: Bearer <token>`.

## 8. Start the telemetry backends (optional)
```powershell
docker compose -f infra/compose.yaml --profile observability up -d --wait
uv run --directory backend python scripts/check_infra_configs.py
```
Prometheus is on port 9090, Alertmanager 9093, Loki 3100 (ready after about 20 s) and Jaeger 16686. Run the second
command after changing a config under `infra/`. On the 8 GB laptop add `--env-file infra/lean-live.env`.

## 9. Switch the action executor on (optional)
Approved actions are carried out by one program on the host, and only while it is open. It needs the logins of step 5,
the demo shop of step 7 after `setup`, and Prometheus of step 8. Start it from the main checkout:
```powershell
uv run --directory backend copilot-executor --dry-run   # says what it would do now, changes nothing, and ends
uv run --directory backend copilot-executor             # on, until Ctrl+C
```
If the shop was started with other env files, repeat them: `--env-file PATH`, with the full path. Ctrl+C switches it
off; an action that has begun is finished first. If the window is closed or the process killed during an action, the
next start marks that action as `unknown` and never repeats it, which can take three minutes. The executor reads no
`.env`. `LOG_LEVEL`, `LOG_DIR` and `PROMETHEUS_URL` can be set in its shell.

## 10. Measure RAM (optional)
```powershell
.\scripts\measure_ram.ps1 -Profile core -Label 16gb
```
This appends a row to [docs/benchmarks/ram.md](benchmarks/ram.md). Note the host-side RAM in use (Task Manager)
in the Notes column.

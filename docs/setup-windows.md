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
```powershell
docker compose -f infra/compose.yaml --profile core up -d --wait
```
All services should report healthy.

## 6. Measure RAM (optional)
```powershell
.\scripts\measure_ram.ps1 -Profile core -Label 16gb
```
This appends a row to [docs/benchmarks/ram.md](benchmarks/ram.md). Note the host-side RAM in use (Task Manager)
in the Notes column.

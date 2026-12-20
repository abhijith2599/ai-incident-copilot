"""Provider check: call every model in models.yaml once and record what each free account can actually use.

Usage (from backend/): uv run python scripts/provider_check.py [--write]
Prints a table, saves config/provider_check/<date>.json, and with --write records entitlement and
header-derived limits in models.yaml. Each call is tiny (8 output tokens).
Exit code 1 only if no model answered.
"""

import argparse
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter

from copilot.core.config import Settings, get_settings
from copilot.core.logging import scrub_text
from copilot.engine.llm_gateway.registry import ModelSpec, Registry, load_registry

CHECK_PROMPT = "Reply with OK."
CHECK_MAX_TOKENS = 8
# Large NIM models can take tens of seconds on a cold start; this check tells slow apart from dead.
TIMEOUT_SECONDS = 60.0
MS_PER_SECOND = 1000
ERROR_DETAIL_CHARS = 200
YAML_LINE_WIDTH = 4096  # never re-wrap flow mappings such as `limits: {...}`
RESULTS_DIR = Path(__file__).resolve().parents[1] / "config" / "provider_check"
# Groq-style headers: the request limit is per day, the token limit per minute. Gemini sends none.
HEADER_LIMITS = {"rpd": "x-ratelimit-limit-requests", "tpm": "x-ratelimit-limit-tokens"}
ENTITLED_BY_STATUS = {"ok": True, "not_entitled": False, "forbidden": False}

CheckStatus = Literal["ok", "no_key", "not_entitled", "forbidden", "rate_limited", "error"]


class CheckResult(BaseModel):
    """Outcome of one model's check. Missing header values are None (unknown), never 0."""

    name: str
    provider: str
    model_id: str
    status: CheckStatus
    http_status: int | None
    latency_ms: int | None
    header_limits: dict[str, int | None]
    error: str | None = None
    checked_at: datetime


def parse_header_limits(headers: httpx.Headers) -> dict[str, int | None]:
    """Read rate-limit headers; absent or non-numeric values become None."""
    limits: dict[str, int | None] = {}
    for field, header in HEADER_LIMITS.items():
        raw = headers.get(header, "")
        limits[field] = int(raw) if raw.isdigit() else None
    return limits


def status_for(response: httpx.Response) -> CheckStatus:
    """Classify an HTTP answer. NIM free accounts answer 404/403 for models they may not use."""
    if response.is_success:
        return "ok"
    match response.status_code:
        case 404:
            return "not_entitled"
        case 403:
            return "forbidden"
        case 429:
            return "rate_limited"
        case _:
            return "error"


def error_detail(response: httpx.Response) -> str:
    """Short, one-line, secret-scrubbed reason from a failed answer: the provider's message, else the body."""
    try:
        body = response.json()
        # Gemini's OpenAI-compatible endpoint wraps the error object in a one-item list.
        first = body[0] if isinstance(body, list) and body else body
        message = first["error"]["message"]
    except (ValueError, KeyError, TypeError, IndexError):
        message = response.text
    return scrub_text(" ".join(str(message).split()))[:ERROR_DETAIL_CHARS]


def _result(spec: ModelSpec, status: CheckStatus, **fields: object) -> CheckResult:
    values: dict[str, object] = {
        "http_status": None,
        "latency_ms": None,
        "header_limits": dict.fromkeys(HEADER_LIMITS),
        **fields,
    }
    return CheckResult.model_validate(
        {
            "name": spec.name,
            "provider": spec.provider.value,
            "model_id": spec.model_id,
            "status": status,
            "checked_at": datetime.now(UTC),
            **values,
        }
    )


def check_model(spec: ModelSpec, client: httpx.Client, api_key: str | None) -> CheckResult:
    """Send one tiny chat completion to `spec` and classify the answer."""
    if not api_key:
        return _result(spec, "no_key")
    payload = {
        "model": spec.model_id,
        "messages": [{"role": "user", "content": CHECK_PROMPT}],
        "max_tokens": CHECK_MAX_TOKENS,
    }
    started = time.perf_counter()
    try:
        response = client.post(
            spec.provider.chat_completions_url,
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return _result(spec, "error", error=type(exc).__name__)
    return _result(
        spec,
        status_for(response),
        http_status=response.status_code,
        error=None if response.is_success else error_detail(response),
        latency_ms=round((time.perf_counter() - started) * MS_PER_SECOND),
        header_limits=parse_header_limits(response.headers),
    )


def run_check(registry: Registry, settings: Settings) -> list[CheckResult]:
    """Check every model in file order; one failure never stops the rest."""
    with httpx.Client() as client:
        results = []
        for spec in registry.models:
            key = settings.api_key(spec.provider.key_env)
            results.append(check_model(spec, client, key.get_secret_value() if key else None))
        return results


def _represent_null(representer: RoundTripRepresenter, _data: None) -> ScalarNode:
    return representer.represent_scalar("tag:yaml.org,2002:null", "null")


def apply_results(path: Path, results: list[CheckResult], today: date) -> None:
    """Record entitlement and header limits in models.yaml, keeping its comments, and re-validate the file."""
    # Round-trip mode keeps the comments and builds only plain data, never arbitrary objects.
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)  # the file's own style, so the diff shows only real changes
    yaml.width = YAML_LINE_WIDTH
    yaml.representer.add_representer(type(None), _represent_null)
    document = yaml.load(path.read_text(encoding="utf-8"))
    by_name = {r.name: r for r in results}
    for entry in document["models"]:
        outcome = by_name.get(entry["name"])
        if outcome is None:
            continue
        if outcome.status in ENTITLED_BY_STATUS:
            entry["entitled"] = ENTITLED_BY_STATUS[outcome.status]
        measured = {k: v for k, v in outcome.header_limits.items() if v is not None}
        if outcome.status == "ok" and measured:
            entry["limits"].update({**measured, "verified_on": today.isoformat(), "source": "headers"})
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        yaml.dump(document, handle)
    load_registry(path)


def save_results(results: list[CheckResult], today: date) -> Path:
    """Write the dated JSON record of this run."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{today.isoformat()}.json"
    payload = "[\n" + ",\n".join(f"  {r.model_dump_json()}" for r in results) + "\n]\n"
    path.write_text(payload, encoding="utf-8", newline="\n")
    return path


def print_table(results: list[CheckResult]) -> None:
    """Print one line per model."""
    print(f"{'name':28} {'provider':11} {'status':13} {'http':5} {'ms':>6} {'rpd':>7} {'tpm':>7}")
    for r in results:
        rpd, tpm = r.header_limits.get("rpd"), r.header_limits.get("tpm")
        print(
            f"{r.name:28} {r.provider:11} {r.status:13} {r.http_status or '-'!s:5} "
            f"{r.latency_ms or '-'!s:>6} {rpd or '-'!s:>7} {tpm or '-'!s:>7}"
        )
    for r in results:
        if r.error:
            print(f"  {r.name}: {r.error}")


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="record results in models.yaml")
    args = parser.parse_args(argv)
    settings = get_settings()
    if not settings.allow_live_llm:
        print("live LLM calls are disabled (ALLOW_LIVE_LLM=false or an offline mode); nothing was checked")
        return 1
    results = run_check(load_registry(settings.models_file), settings)
    print_table(results)
    today = datetime.now(UTC).date()
    print(f"saved {save_results(results, today)}")
    if args.write:
        apply_results(settings.models_file, results, today)
        print(f"updated {settings.models_file}")
    return 0 if any(r.status == "ok" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

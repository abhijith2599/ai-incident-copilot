"""Provider check: call every model in models.yaml once and record what each free account can actually use.

Usage (from backend/): uv run python -m scripts.provider_check [--write]
Prints a table, saves config/provider_check/<UTC time>.json, and with --write records entitlement and
header-derived limits in models.yaml, validated before the file is replaced.
Each call is tiny (8 output tokens) and reserved in the quota store, like every other call. Without that
database the check still works, but says that its calls are not counted.
Exit code 1 if no model answered or models.yaml could not be updated.
"""

import argparse
import asyncio
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter

from copilot.core.config import Settings, get_settings
from copilot.core.constants import REDACTED
from copilot.core.logging import scrub_text
from copilot.engine.llm_gateway.registry import ModelSpec, Provider, Registry, load_registry
from scripts.check_ledger import CheckLedger, open_ledger

CHECK_PROMPT = "Reply with OK."
CHECK_MAX_TOKENS = 8
# Large NIM models can take tens of seconds on a cold start; this check tells slow apart from dead.
TIMEOUT_SECONDS = 60.0
MS_PER_SECOND = 1000
ERROR_DETAIL_CHARS = 200
YAML_LINE_WIDTH = 4096  # never re-wrap flow mappings such as `limits: {...}`
RESULTS_DIR = Path(__file__).resolve().parents[1] / "config" / "provider_check"
LIMIT_FIELDS = ("rpd", "tpm")
# Only Groq's headers are known to mean requests per day and tokens per minute; others are ignored.
HEADER_LIMITS = {Provider.GROQ: {"rpd": "x-ratelimit-limit-requests", "tpm": "x-ratelimit-limit-tokens"}}
HEADER_SOURCE = "headers"
ENTITLED_BY_STATUS = {"ok": True, "not_entitled": False, "forbidden": False}

CheckStatus = Literal["ok", "no_key", "not_entitled", "forbidden", "rate_limited", "limit_reached", "error"]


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
    counted: bool = False  # in our quota store
    checked_at: datetime


def parse_header_limits(provider: Provider, headers: httpx.Headers) -> dict[str, int | None]:
    """Read the provider's rate-limit headers; absent, zero or non-numeric values become None (unknown)."""
    limits: dict[str, int | None] = dict.fromkeys(LIMIT_FIELDS)
    for field, header in HEADER_LIMITS.get(provider, {}).items():
        raw = headers.get(header, "")
        value = int(raw) if raw.isascii() and raw.isdecimal() else 0
        limits[field] = value or None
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


def error_detail(response: httpx.Response, api_key: str) -> str:
    """Short, one-line, secret-free reason from a failed answer: the provider's message, else the body."""
    try:
        body = response.json()
        # Gemini's OpenAI-compatible endpoint wraps the error object in a one-item list.
        first = body[0] if isinstance(body, list) and body else body
        message = first["error"]["message"]
    except (ValueError, KeyError, TypeError, IndexError):
        message = response.text
    # Drop the key we sent even if no pattern knows its format; scrub before cutting so no key is cut in half.
    text = " ".join(str(message).replace(api_key, REDACTED).split())
    return scrub_text(text)[:ERROR_DETAIL_CHARS]


def _result(spec: ModelSpec, status: CheckStatus, **fields: object) -> CheckResult:
    values: dict[str, object] = {
        "http_status": None,
        "latency_ms": None,
        "header_limits": dict.fromkeys(LIMIT_FIELDS),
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
    except (
        httpx.HTTPError,
        UnicodeEncodeError,
    ) as exc:  # UnicodeEncodeError: a non-ASCII character in the key
        return _result(spec, "error", error=type(exc).__name__)
    return _result(
        spec,
        status_for(response),
        http_status=response.status_code,
        error=None if response.is_success else error_detail(response, api_key),
        latency_ms=round((time.perf_counter() - started) * MS_PER_SECOND),
        header_limits=parse_header_limits(spec.provider, response.headers),
    )


async def run_check(registry: Registry, settings: Settings, ledger: CheckLedger) -> list[CheckResult]:
    """Check every model in file order; one failure never stops the rest."""
    results = []
    with httpx.Client(trust_env=False) as client:
        for spec in registry.models:
            key = settings.api_key(spec.provider.key_env)
            if key is None:
                results.append(_result(spec, "no_key"))
                continue
            place = await ledger.reserve(spec)
            if place.refusal is not None:
                results.append(_result(spec, "limit_reached", error=place.refusal))
                continue
            outcome = await asyncio.to_thread(check_model, spec, client, key.get_secret_value())
            results.append(outcome.model_copy(update={"counted": place.counted}))
    return results


async def _check_all(registry: Registry, settings: Settings) -> list[CheckResult]:
    async with open_ledger(registry, settings) as ledger:
        return await run_check(registry, settings, ledger)


def _represent_null(representer: RoundTripRepresenter, _data: None) -> ScalarNode:
    return representer.represent_scalar("tag:yaml.org,2002:null", "null")


def _round_trip_yaml() -> YAML:
    # Round-trip mode keeps the comments and builds only plain data, never arbitrary objects.
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)  # the file's own style, so the diff shows only real changes
    yaml.width = YAML_LINE_WIDTH
    yaml.representer.add_representer(type(None), _represent_null)
    return yaml


def _apply_one(entry: dict[str, Any], outcome: CheckResult, today: date, proven: set[str]) -> list[str]:
    """Update one models.yaml entry in place; return warnings for changes that were deliberately skipped."""
    warnings = []
    if outcome.status in ENTITLED_BY_STATUS:
        entitled = ENTITLED_BY_STATUS[outcome.status]
        if entitled or outcome.provider in proven:
            entry["entitled"] = entitled
        else:
            warnings.append(
                f"{outcome.name}: {outcome.status}, but no {outcome.provider} model answered; "
                "likely a key or account problem, entitlement not recorded"
            )
    measured = {k: v for k, v in outcome.header_limits.items() if v is not None}
    if outcome.status == "ok" and measured:
        source = entry["limits"].get("source")
        if source in (None, HEADER_SOURCE):
            entry["limits"].update({**measured, "verified_on": today.isoformat(), "source": HEADER_SOURCE})
        elif any(entry["limits"].get(k) != v for k, v in measured.items()):
            warnings.append(f"{outcome.name}: limits have source {source}; header values {measured} differ")
    return warnings


def apply_results(path: Path, results: list[CheckResult], today: date) -> list[str]:
    """Record entitlement and header limits in models.yaml, keeping its comments.

    The new file is validated as a registry before it replaces the old one, so a bad value never lands on
    disk. Entitlement is set false only when another model of the same provider answered in this run,
    because a provider-wide 403/404 means a key or account problem, not a model one.

    Returns:
        Warnings for updates that were skipped.

    Raises:
        ValueError: The updated file would not be a valid registry; models.yaml is left unchanged.
    """
    yaml = _round_trip_yaml()
    document = yaml.load(path.read_text(encoding="utf-8"))
    by_name = {r.name: r for r in results}
    proven = {r.provider for r in results if r.status == "ok"}
    warnings: list[str] = []
    for entry in document["models"]:
        if (outcome := by_name.get(entry["name"])) is not None:
            warnings += _apply_one(entry, outcome, today, proven)
    staged = path.with_name(path.name + ".tmp")
    with staged.open("w", encoding="utf-8", newline="\n") as handle:
        yaml.dump(document, handle)
    try:
        load_registry(staged)
    except ValidationError as exc:
        staged.unlink()
        raise ValueError(f"{path.name} left unchanged; the update would be invalid: {exc}") from exc
    staged.replace(path)
    return warnings


def save_results(results: list[CheckResult], run_at: datetime) -> Path:
    """Write this run's JSON record, named by its UTC start time so runs on the same day never overwrite."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{run_at:%Y-%m-%dT%H%MZ}.json"
    payload = "[\n" + ",\n".join(f"  {r.model_dump_json()}" for r in results) + "\n]\n"
    path.write_text(payload, encoding="utf-8", newline="\n")
    return path


def print_table(results: list[CheckResult]) -> None:
    """Print one line per model."""
    print(f"{'name':28} {'provider':11} {'status':13} {'http':5} {'ms':>6} {'rpd':>7} {'tpm':>7}  counted")
    for r in results:
        rpd, tpm = r.header_limits.get("rpd"), r.header_limits.get("tpm")
        print(
            f"{r.name:28} {r.provider:11} {r.status:13} {r.http_status or '-'!s:5} "
            f"{r.latency_ms or '-'!s:>6} {rpd or '-'!s:>7} {tpm or '-'!s:>7}  {'yes' if r.counted else 'no'}"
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
    run_at = datetime.now(UTC)
    results = asyncio.run(_check_all(load_registry(settings.models_file), settings))
    print_table(results)
    print(f"saved {save_results(results, run_at)}")
    if args.write:
        try:
            warnings = apply_results(settings.models_file, results, run_at.date())
        except ValueError as exc:
            print(exc)
            return 1
        for warning in warnings:
            print(f"warning: {warning}")
        print(f"updated {settings.models_file}")
    return 0 if any(r.status == "ok" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

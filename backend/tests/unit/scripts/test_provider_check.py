import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from copilot.core.config import Settings
from copilot.engine.llm_gateway.registry import ModelSpec, Provider, Registry, load_registry
from scripts.provider_check import (
    CHECK_MAX_TOKENS,
    CHECK_PROMPT,
    ERROR_DETAIL_CHARS,
    CheckResult,
    apply_results,
    check_model,
    main,
    run_check,
)

OK_BODY = {"choices": [{"message": {"content": "OK"}}]}
TODAY = date(2026, 12, 20)


def spec(name: str, provider: str = "groq", model_id: str = "openai/gpt-oss-20b") -> ModelSpec:
    reset_tz = "America/Los_Angeles" if provider == "gemini" else "UTC"
    return ModelSpec.model_validate(
        {
            "name": name,
            "provider": provider,
            "model_id": model_id,
            "tier": "fast",
            "limits": {"reset_tz": reset_tz},
            "max_input_tokens_per_call": 5500,
            "max_output_tokens": 1500,
            "json_schema": True,
            "tools": True,
        }
    )


def result(name: str, status: str, header_limits: dict[str, int | None] | None = None) -> CheckResult:
    return CheckResult.model_validate(
        {
            "name": name,
            "provider": "groq",
            "model_id": "m",
            "status": status,
            "http_status": None,
            "latency_ms": None,
            "header_limits": header_limits or {"rpd": None, "tpm": None},
            "checked_at": "2026-12-20T10:00:00Z",
        }
    )


@respx.mock
def test_ok_reads_groq_headers() -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(
        200,
        json=OK_BODY,
        headers={"x-ratelimit-limit-requests": "1000", "x-ratelimit-limit-tokens": "8000"},
    )
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, "gsk-test")
    assert outcome.status == "ok"
    assert outcome.http_status == 200
    assert outcome.header_limits == {"rpd": 1000, "tpm": 8000}
    assert outcome.latency_ms is not None


@respx.mock
def test_request_is_one_tiny_authenticated_call() -> None:
    route = respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    with httpx.Client() as client:
        check_model(spec("g"), client, "gsk-test")
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer gsk-test"
    body: dict[str, Any] = json.loads(request.content)
    assert body == {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": CHECK_PROMPT}],
        "max_tokens": CHECK_MAX_TOKENS,
    }


@respx.mock
def test_absent_headers_are_null() -> None:
    respx.post(Provider.GEMINI.chat_completions_url).respond(200, json=OK_BODY)
    with httpx.Client() as client:
        outcome = check_model(spec("gem", "gemini", "gemini-x"), client, "key")
    assert outcome.header_limits == {"rpd": None, "tpm": None}


@respx.mock
def test_unparseable_header_is_null() -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(
        200, json=OK_BODY, headers={"x-ratelimit-limit-requests": "1000;w=86400"}
    )
    with httpx.Client() as client:
        assert check_model(spec("g"), client, "k").header_limits["rpd"] is None


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [(404, "not_entitled"), (403, "forbidden"), (429, "rate_limited"), (500, "error"), (400, "error")],
)
@respx.mock
def test_http_status_mapping(status_code: int, expected: str) -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(status_code, json={"error": "x"})
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, "k")
    assert outcome.status == expected
    assert outcome.http_status == status_code


@respx.mock
def test_timeout_is_error() -> None:
    respx.post(Provider.GROQ.chat_completions_url).mock(side_effect=httpx.ReadTimeout("slow"))
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, "k")
    assert outcome.status == "error"
    assert outcome.http_status is None
    assert outcome.error == "ReadTimeout"


@respx.mock
def test_http_error_records_scrubbed_short_detail() -> None:
    leaked = "gsk_" + "a" * 40
    body = {"error": {"message": f"bad model, key {leaked} " + "x" * 500}}
    respx.post(Provider.GROQ.chat_completions_url).respond(400, json=body)
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, "k")
    assert outcome.error is not None
    assert outcome.error.startswith("bad model")
    assert leaked not in outcome.error
    assert len(outcome.error) <= ERROR_DETAIL_CHARS


@respx.mock
def test_gemini_list_wrapped_error_is_unwrapped() -> None:
    body = [{"error": {"code": 503, "message": "high\n  demand", "status": "UNAVAILABLE"}}]
    respx.post(Provider.GEMINI.chat_completions_url).respond(503, json=body)
    with httpx.Client() as client:
        assert check_model(spec("g", "gemini"), client, "k").error == "high demand"


@respx.mock
def test_success_has_no_error() -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    with httpx.Client() as client:
        assert check_model(spec("g"), client, "k").error is None


@respx.mock
def test_missing_key_is_reported_not_raised() -> None:
    route = respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, None)
    assert outcome.status == "no_key"
    assert not route.called


@respx.mock
def test_check_continues_after_404_and_429() -> None:
    url = Provider.GROQ.chat_completions_url
    respx.post(url, json__model="missing").respond(404)
    respx.post(url, json__model="busy").respond(429)
    respx.post(url, json__model="fine").respond(200, json=OK_BODY)
    registry = Registry(
        models=[spec("a", model_id="missing"), spec("b", model_id="busy"), spec("c", model_id="fine")]
    )
    settings = Settings(groq_api_key=SecretStr("k"))
    assert [r.status for r in run_check(registry, settings)] == ["not_entitled", "rate_limited", "ok"]


def test_apply_results_sets_entitlement_and_header_limits_keeping_comments(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "# keep me\nmodels:\n"
        + "".join(
            f"  - name: {n}\n    provider: groq\n    model_id: m\n    tier: fast\n"
            "    limits: {reset_tz: UTC}\n    max_input_tokens_per_call: 5500\n"
            "    max_output_tokens: 1500\n    json_schema: true\n    tools: true\n"
            for n in ("ok-model", "missing-model", "busy-model")
        ),
        encoding="utf-8",
    )
    results = [
        result("ok-model", "ok", {"rpd": 1000, "tpm": 8000}),
        result("missing-model", "not_entitled"),
        result("busy-model", "rate_limited"),
    ]
    apply_results(path, results, TODAY)
    assert path.read_text(encoding="utf-8").startswith("# keep me")
    models = {m.name: m for m in load_registry(path).models}
    assert models["ok-model"].entitled is True
    assert models["ok-model"].limits.rpd == 1000
    assert models["ok-model"].limits.tpm == 8000
    assert models["ok-model"].limits.verified_on == TODAY
    assert models["ok-model"].limits.source == "headers"
    assert models["missing-model"].entitled is False
    assert models["busy-model"].entitled is None


def test_main_refuses_offline_modes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("ALLOW_LIVE_LLM", "false")
    assert main([]) == 1
    assert "live" in capsys.readouterr().out


def test_apply_results_without_changes_keeps_file_byte_identical(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[3] / "config" / "models.yaml"
    target = tmp_path / "models.yaml"
    target.write_bytes(source.read_bytes())
    apply_results(target, [], TODAY)
    assert target.read_bytes() == source.read_bytes()


def test_apply_results_keeps_section_comments_in_place(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[3] / "config" / "models.yaml"
    target = tmp_path / "models.yaml"
    target.write_bytes(source.read_bytes())
    last_groq = CheckResult.model_validate(
        {
            "name": "prompt-guard",
            "provider": "groq",
            "model_id": "meta-llama/llama-prompt-guard-2-22m",
            "status": "ok",
            "http_status": 200,
            "latency_ms": 1,
            "header_limits": {"rpd": 100, "tpm": 15000},
            "checked_at": "2026-12-20T00:00:00Z",
        }
    )
    apply_results(target, [last_groq], TODAY)
    lines = target.read_text(encoding="utf-8").splitlines()
    comment = next(i for i, line in enumerate(lines) if line.lstrip().startswith("# NVIDIA NIM"))
    assert lines[comment + 1].lstrip().startswith("- name:")
    assert load_registry(target).models[6].entitled is True

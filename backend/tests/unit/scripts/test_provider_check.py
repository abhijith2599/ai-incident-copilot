import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from copilot.core.config import Settings
from copilot.engine.llm_gateway.registry import ModelSpec, Provider, Registry
from scripts.provider_check import (
    CHECK_MAX_TOKENS,
    CHECK_PROMPT,
    ERROR_DETAIL_CHARS,
    CheckResult,
    check_model,
    error_detail,
    main,
    run_check,
    save_results,
)

OK_BODY = {"choices": [{"message": {"content": "OK"}}]}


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


def test_main_refuses_offline_modes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("ALLOW_LIVE_LLM", "false")
    assert main([]) == 1
    assert "live" in capsys.readouterr().out


@respx.mock
def test_key_in_any_format_is_removed_from_error_detail() -> None:
    plain_key = "plainsecret123"
    respx.post(Provider.GROQ.chat_completions_url).respond(401, text=f"<html>bad key {plain_key}</html>")
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, plain_key)
    assert outcome.error is not None
    assert plain_key not in outcome.error


def test_error_detail_redacts_before_truncating() -> None:
    leaked = "gsk_" + "b" * 40
    response = httpx.Response(400, text="x " * (ERROR_DETAIL_CHARS // 2 - 5) + leaked)
    assert "gsk_" not in error_detail(response, "unrelated")


def test_non_ascii_key_is_reported_not_raised() -> None:
    with httpx.Client() as client:
        outcome = check_model(spec("g"), client, "key\u201d")
    assert outcome.status == "error"
    assert outcome.error == "UnicodeEncodeError"


@pytest.mark.parametrize("raw", ["0", "-5", "1e3", " "])
@respx.mock
def test_zero_or_odd_header_values_are_unknown(raw: str) -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(
        200, json=OK_BODY, headers={"x-ratelimit-limit-requests": raw}
    )
    with httpx.Client() as client:
        assert check_model(spec("g"), client, "k").header_limits["rpd"] is None


@respx.mock
def test_headers_of_other_providers_are_ignored() -> None:
    respx.post(Provider.NIM.chat_completions_url).respond(
        200, json=OK_BODY, headers={"x-ratelimit-limit-requests": "40"}
    )
    with httpx.Client() as client:
        outcome = check_model(spec("n", "nim", "nvidia/x"), client, "k")
    assert outcome.header_limits == {"rpd": None, "tpm": None}


@respx.mock
def test_main_saves_a_run_record_and_exits_by_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.provider_check.RESULTS_DIR", tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "k")
    registry = Registry(models=[spec("a")])
    monkeypatch.setattr("scripts.provider_check.load_registry", lambda _path: registry)
    route = respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    assert main([]) == 0
    route.respond(500)
    assert main([]) == 1
    records = sorted(tmp_path.glob("*.json"))
    assert records
    saved = [CheckResult.model_validate(r) for r in json.loads(records[-1].read_text(encoding="utf-8"))]
    assert [r.name for r in saved] == ["a"]


def test_save_results_names_file_by_utc_minute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.provider_check.RESULTS_DIR", tmp_path)
    path = save_results([], datetime(2026, 12, 20, 9, 5, tzinfo=UTC))
    assert path.name == "2026-12-20T0905Z.json"

from datetime import date
from pathlib import Path

import pytest

from copilot.engine.llm_gateway.registry import load_registry
from scripts.provider_check import CheckResult, apply_results

TODAY = date(2026, 12, 20)
REAL_MODELS_FILE = Path(__file__).resolve().parents[3] / "config" / "models.yaml"


def result(
    name: str, status: str, header_limits: dict[str, int | None] | None = None, provider: str = "groq"
) -> CheckResult:
    return CheckResult.model_validate(
        {
            "name": name,
            "provider": provider,
            "model_id": "m",
            "status": status,
            "http_status": None,
            "latency_ms": None,
            "header_limits": header_limits or {"rpd": None, "tpm": None},
            "checked_at": "2026-12-20T10:00:00Z",
        }
    )


def models_file(tmp_path: Path, names: tuple[str, ...], limits: str = "{reset_tz: UTC}") -> Path:
    path = tmp_path / "models.yaml"
    path.write_text(
        "# keep me\nmodels:\n"
        + "".join(
            f"  - name: {n}\n    provider: groq\n    model_id: m\n    tier: fast\n"
            f"    limits: {limits}\n    max_input_tokens_per_call: 5500\n"
            "    max_output_tokens: 1500\n    json_schema: true\n    tools: true\n    entitled: null\n"
            for n in names
        ),
        encoding="utf-8",
    )
    return path


def copy_of_real_file(tmp_path: Path) -> Path:
    target = tmp_path / "models.yaml"
    target.write_bytes(REAL_MODELS_FILE.read_bytes())
    return target


def test_sets_entitlement_and_header_limits_keeping_comments(tmp_path: Path) -> None:
    path = models_file(tmp_path, ("ok-model", "missing-model", "denied-model", "busy-model"))
    results = [
        result("ok-model", "ok", {"rpd": 1000, "tpm": 8000}),
        result("missing-model", "not_entitled"),
        result("denied-model", "forbidden"),
        result("busy-model", "rate_limited"),
    ]
    assert apply_results(path, results, TODAY) == []
    assert path.read_text(encoding="utf-8").startswith("# keep me")
    models = {m.name: m for m in load_registry(path).models}
    assert models["ok-model"].entitled is True
    assert models["ok-model"].limits.rpd == 1000
    assert models["ok-model"].limits.tpm == 8000
    assert models["ok-model"].limits.verified_on == TODAY
    assert models["ok-model"].limits.source == "headers"
    assert models["missing-model"].entitled is False
    assert models["denied-model"].entitled is False
    assert models["busy-model"].entitled is None


def test_provider_wide_denial_is_not_recorded(tmp_path: Path) -> None:
    path = models_file(tmp_path, ("a", "b"))
    warnings = apply_results(path, [result("a", "forbidden"), result("b", "not_entitled")], TODAY)
    assert len(warnings) == 2
    assert all(m.entitled is None for m in load_registry(path).models)


def test_transient_failure_keeps_earlier_entitlement(tmp_path: Path) -> None:
    path = models_file(tmp_path, ("a",))
    apply_results(path, [result("a", "ok")], TODAY)
    apply_results(path, [result("a", "error")], TODAY)
    assert load_registry(path).models[0].entitled is True


def test_invalid_update_leaves_file_unchanged(tmp_path: Path) -> None:
    path = models_file(tmp_path, ("a",))
    before = path.read_bytes()
    # 6000 TPM cannot hold the 5500 + 1500 token call budget, so the registry rejects it.
    with pytest.raises(ValueError, match="left unchanged"):
        apply_results(path, [result("a", "ok", {"rpd": 100, "tpm": 6000})], TODAY)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_console_sourced_limits_are_not_relabelled(tmp_path: Path) -> None:
    console = "{reset_tz: UTC, tpd: 200000, verified_on: '2026-12-19', source: console}"
    path = models_file(tmp_path, ("a",), limits=console)
    warnings = apply_results(path, [result("a", "ok", {"rpd": 100, "tpm": 8000})], TODAY)
    limits = load_registry(path).models[0].limits
    assert len(warnings) == 1
    assert limits.source == "console"
    assert limits.rpd is None


def test_without_changes_keeps_real_file_byte_identical(tmp_path: Path) -> None:
    target = copy_of_real_file(tmp_path)
    apply_results(target, [], TODAY)
    assert target.read_bytes() == REAL_MODELS_FILE.read_bytes()


def test_keeps_section_comments_in_place(tmp_path: Path) -> None:
    target = copy_of_real_file(tmp_path)
    apply_results(target, [result("prompt-guard", "ok", {"rpd": 100, "tpm": 15000})], TODAY)
    lines = target.read_text(encoding="utf-8").splitlines()
    comment = next(i for i, line in enumerate(lines) if line.lstrip().startswith("# NVIDIA NIM"))
    assert lines[comment + 1].lstrip().startswith("- name:")
    assert {m.name: m for m in load_registry(target).models}["prompt-guard"].entitled is True


def test_matching_header_values_do_not_warn(tmp_path: Path) -> None:
    docs = "{reset_tz: UTC, rpd: 100, tpm: 8000, verified_on: '2026-12-19', source: docs}"
    path = models_file(tmp_path, ("a",), limits=docs)
    assert apply_results(path, [result("a", "ok", {"rpd": 100, "tpm": 8000})], TODAY) == []
    assert load_registry(path).models[0].limits.source == "docs"

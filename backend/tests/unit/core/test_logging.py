import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from copilot.core.config import Settings
from copilot.core.constants import REDACTED
from copilot.core.logging import (
    HANDLER_NAME_PREFIX,
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    redact,
    scrub_text,
)

FAKE_GEMINI_KEY = "AIza" + "x" * 35
FAKE_GOOGLE_AQ_KEY = "AQ." + "z" * 45
FAKE_OPENROUTER_KEY = "sk-or-v1-" + "a" * 64
FAKE_JWT = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + "." + "c" * 20


class Credentials(BaseModel):
    api_key: str
    region: str


@pytest.fixture(autouse=True)
def clean_logging() -> Iterator[None]:
    clear_log_context()
    yield
    clear_log_context()
    root = logging.getLogger()
    for handler in [h for h in root.handlers if (h.get_name() or "").startswith(HANDLER_NAME_PREFIX)]:
        root.removeHandler(handler)
        handler.close()


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "redis_url": "redis://localhost:6379/0",
        "log_json": True,
        **overrides,
    }
    return Settings.model_validate(values)


def json_lines(text: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if (h.get_name() or "").startswith(HANDLER_NAME_PREFIX)]


def test_redact_masks_sensitive_keys_at_any_depth() -> None:
    event = {"api_key": "k", "nested": {"Authorization": "Bearer t", "items": [{"password": "p"}]}, "ok": 1}
    assert redact(event) == {
        "api_key": REDACTED,
        "nested": {"Authorization": REDACTED, "items": [{"password": REDACTED}]},
        "ok": 1,
    }


@pytest.mark.parametrize(
    "key",
    ["groq_api_key", "x-api-key", "access_token", "token", "Set-Cookie", "db_password", "email", "client_ip"],
)
def test_redact_masks_secret_field_names(key: str) -> None:
    assert redact({key: "v"}) == {key: REDACTED}


@pytest.mark.parametrize(
    "key",
    ["input_tokens", "output_tokens", "token_count", "max_token", "token_budget", "key_count", "monkey"],
)
def test_redact_keeps_ordinary_field_names(key: str) -> None:
    assert redact({key: 5}) == {key: 5}


@pytest.mark.parametrize("secret", [FAKE_GEMINI_KEY, FAKE_GOOGLE_AQ_KEY, FAKE_OPENROUTER_KEY, FAKE_JWT])
def test_redact_masks_provider_keys_inside_text(secret: str) -> None:
    assert redact({"error": f"bad key {secret} sent"}) == {"error": f"bad key {REDACTED} sent"}


@pytest.mark.parametrize("glue", ["my_", "KEY-", "x"])
def test_redact_masks_a_key_with_a_word_glued_to_it(glue: str) -> None:
    assert redact({"error": f"{glue}{FAKE_GEMINI_KEY}"}) == {"error": f"{glue}{REDACTED}"}


def test_redact_masks_dsn_password_and_bearer_tokens() -> None:
    event = {
        "dsn": "postgresql://copilot:hunter2@db:5432/copilot",
        "header": "Authorization: Bearer abcdefghijklmnop.qrstuvwx",
    }
    assert redact(event) == {
        "dsn": f"postgresql://{REDACTED}@db:5432/copilot",
        "header": f"Authorization: {REDACTED}",
    }


@pytest.mark.parametrize(
    "text",
    [
        "disk-pressure-on-node-worker-01",
        "task-reconcile-orders-nightly-batch",
        "risk-score-recalc-job",
        "FAQ.how-to-restart-the-orders-service",
    ],
)
def test_redact_keeps_incident_names_that_look_like_keys(text: str) -> None:
    assert redact({"alert_name": text}) == {"alert_name": text}


def test_redact_masks_secrets_inside_exceptions_models_and_sets() -> None:
    event = {
        "error": RuntimeError(f"bad key {FAKE_GEMINI_KEY}"),
        "creds": Credentials(api_key="plain-secret", region="us"),
        "keys": {FAKE_GEMINI_KEY},
    }
    assert redact(event) == {
        "error": f"bad key {REDACTED}",
        "creds": {"api_key": REDACTED, "region": "us"},
        "keys": [REDACTED],
    }


def test_rendered_line_is_scrubbed_even_for_stdlib_format_args(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings())
    logging.getLogger("lib").warning("config %s", {"key": FAKE_GEMINI_KEY})
    out = capsys.readouterr().out
    assert FAKE_GEMINI_KEY not in out
    assert REDACTED in out


def test_exception_objects_logged_by_app_code_are_scrubbed(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings())
    get_logger("test").warning("call_failed", error=RuntimeError(f"bad key {FAKE_GEMINI_KEY}"))
    assert FAKE_GEMINI_KEY not in capsys.readouterr().out


def test_lowercase_log_level_is_accepted() -> None:
    assert settings(log_level="debug").log_level == "DEBUG"


def test_invalid_noisy_logger_level_is_rejected() -> None:
    with pytest.raises(ValueError, match="noisy_loggers"):
        settings(noisy_loggers={"httpx": "LOUD"})


def test_setup_is_idempotent() -> None:
    configure_logging(settings())
    configure_logging(settings())
    assert len(our_handlers()) == 1


def test_json_line_has_event_level_and_bound_ids(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings())
    bind_log_context(run_id="run-1", request_id="req-1")
    get_logger("test").info("run_started", api_key="secret", step=2)
    line = json_lines(capsys.readouterr().out)[-1]
    assert line["event"] == "run_started"
    assert line["level"] == "info"
    assert line["run_id"] == "run-1"
    assert line["request_id"] == "req-1"
    assert line["api_key"] == REDACTED
    assert line["step"] == 2
    assert "timestamp" in line


def test_bind_log_context_rejects_unknown_ids() -> None:
    with pytest.raises(ValueError, match="user_email"):
        bind_log_context(user_email="x@example.com")


def test_library_loggers_use_the_same_pipeline(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings())
    logging.getLogger("some.library").warning("disk %s", "full")
    line = json_lines(capsys.readouterr().out)[-1]
    assert line["event"] == "disk full"
    assert line["level"] == "warning"


def test_noisy_library_levels_come_from_settings() -> None:
    configure_logging(settings(noisy_loggers={"httpx": "ERROR"}))
    assert logging.getLogger("httpx").level == logging.ERROR


def test_rotating_file_handler_when_log_dir_is_set(tmp_path: Path) -> None:
    configure_logging(settings(log_dir=tmp_path, log_retention_days=3))
    get_logger("test").info("written_to_file")
    for handler in our_handlers():
        handler.flush()
    files = list(tmp_path.glob("*.log"))
    assert [f.name for f in files] == ["copilot-api.log"]
    assert "written_to_file" in files[0].read_text(encoding="utf-8")
    assert len(our_handlers()) == 2


ROW_DETAIL = "DETAIL:  Failing row contains (1, first-secret,\nsecond-secret)."


@pytest.mark.parametrize("use_stdlib", [False, True], ids=["structlog", "stdlib"])
def test_database_error_detail_is_cut_from_tracebacks(
    capsys: pytest.CaptureFixture[str], use_stdlib: bool
) -> None:
    configure_logging(settings())
    log = logging.getLogger("db") if use_stdlib else get_logger("db")

    try:
        try:
            raise ValueError(f"row refused\n{ROW_DETAIL}")
        except ValueError as cause:
            raise RuntimeError(f"wrapped\n{ROW_DETAIL}\n[SQL: INSERT INTO t]") from cause
    except RuntimeError:
        log.exception("write_failed")

    [line] = json_lines(capsys.readouterr().out)
    trace = str(line["exception"])
    assert "secret" not in trace
    assert trace.count("DETAIL: [REDACTED]") == 2
    assert "The above exception was the direct cause" in trace
    assert "[SQL: INSERT INTO t]" in trace


@pytest.mark.parametrize("glue", ["my_", "KEY-", "x"])
def test_redact_masks_a_login_token_with_a_word_glued_to_it(glue: str) -> None:
    assert redact({"error": f"{glue}{FAKE_JWT} refused"}) == {"error": f"{glue}{REDACTED} refused"}


def test_a_token_of_the_api_is_masked_inside_text() -> None:
    token = "copilot_api_" + "A-_9" * 10 + "abc"

    assert token not in scrub_text(f"the request carried {token}.")

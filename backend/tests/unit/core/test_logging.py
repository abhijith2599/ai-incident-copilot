import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from copilot.core.config import Settings
from copilot.core.constants import REDACTED
from copilot.core.logging import (
    HANDLER_NAME_PREFIX,
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    redact,
)

FAKE_GEMINI_KEY = "AIza" + "x" * 35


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


@pytest.mark.parametrize("key", ["groq_api_key", "x-api-key", "access_token", "Set-Cookie", "db_password"])
def test_redact_masks_secret_field_names(key: str) -> None:
    assert redact({key: "v"}) == {key: REDACTED}


@pytest.mark.parametrize("key", ["input_tokens", "output_tokens", "key_count", "monkey"])
def test_redact_keeps_ordinary_field_names(key: str) -> None:
    assert redact({key: 5}) == {key: 5}


def test_redact_masks_provider_keys_inside_text() -> None:
    assert redact({"error": f"bad key {FAKE_GEMINI_KEY} sent"}) == {"error": f"bad key {REDACTED} sent"}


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
    assert len(files) == 1
    assert "written_to_file" in files[0].read_text(encoding="utf-8")
    assert len(our_handlers()) == 2

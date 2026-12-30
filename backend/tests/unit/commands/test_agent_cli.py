"""Arguments, exit codes and what is said when something is missing."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from copilot import agent_cli
from copilot.agent_cli import main
from copilot.core.config import get_settings
from copilot.engine.agent.contracts import RunReport, RunRequest, RunStatus
from copilot.engine.agent.errors import RunNotStoredError, RunTimeoutError
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from tests.unit.engine.agent.parts import INCIDENT, RECORDED, run_request
from tests.unit.engine.agent.run_store_contract import report

RUN = ["run", "--snapshot", INCIDENT]
LATER = datetime(2026, 12, 31, 8, tzinfo=UTC)
type Outcome = Callable[..., Awaitable[tuple[RunRequest, RunReport]]]


def ends_with(outcome: RunStatus | BaseException, seen: dict[str, Any] | None = None) -> Outcome:
    async def run(*_: Any, **options: Any) -> tuple[RunRequest, RunReport]:
        if seen is not None:
            seen.update(options)
        if isinstance(outcome, BaseException):
            raise outcome
        return run_request(), report(outcome)

    return run


@pytest.mark.parametrize(
    ("outcome", "code", "said"),
    [
        (RunStatus.DIAGNOSED, 0, "copilot record"),
        (RunStatus.NOT_ENOUGH_EVIDENCE, 3, "copilot record"),
        (RunStatus.NOT_DIAGNOSED, 3, "copilot record"),
        (LlmDeferredError(DeferReason.DAY_LIMIT, retry_at=LATER), 4, "after 2026-12-31 08:00:00 UTC"),
        (LlmDeferredError(DeferReason.ATTEMPTS_USED_UP), 4, "again later"),
        (LlmDeferredError(DeferReason.REQUEST_REFUSED), 4, "will not help"),
        (RunTimeoutError(), 4, "agent.time_used_up"),
        (asyncio.CancelledError(), 130, "Interrupted"),
        (RuntimeError("secret words"), 1, "unexpected RuntimeError"),
    ],
)
def test_every_end_has_its_exit_code(
    outcome: RunStatus | BaseException,
    code: int,
    said: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(agent_cli, "run_incident", ends_with(outcome))

    assert main(RUN) == code
    printed = capsys.readouterr()
    assert said in printed.err
    assert "secret words" not in printed.err + printed.out
    assert bool(printed.out) is isinstance(outcome, RunStatus)


def test_a_report_that_was_not_stored_is_still_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = uuid4()
    error = RunNotStoredError(run_id, report(RunStatus.DIAGNOSED))
    monkeypatch.setattr(agent_cli, "run_incident", ends_with(error))

    assert main(RUN) == 1
    printed = capsys.readouterr()
    assert "DIAGNOSED" in printed.out
    assert f"{run_id} could not be stored" in printed.err


@pytest.mark.parametrize(("flags", "pinned"), [([], False), (["--failover"], False), (["--pinned"], True)])
def test_failover_is_the_default(flags: list[str], pinned: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(agent_cli, "run_incident", ends_with(RunStatus.DIAGNOSED, seen))

    main([*RUN, *flags])

    assert seen["pinned"] is pinned


@pytest.mark.parametrize(
    "arguments",
    [[], ["run"], ["run", "--snapshot", "../x"], [*RUN, "--pinned", "--failover"], ["record", "7", "x.json"]],
)
def test_bad_arguments_exit_with_two(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(arguments)

    assert caught.value.code == 2


def failure(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    assert main(arguments) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    return " ".join(printed.err.split())


def test_a_missing_snapshot_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path))

    assert f"There is no snapshot {INCIDENT}" in failure(RUN, capsys)


def test_a_damaged_snapshot_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / INCIDENT).mkdir()
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path))

    assert "The snapshot is malformed." in failure(RUN, capsys)


def test_a_missing_signing_key_is_named_and_not_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SNAPSHOT_DIR", str(RECORDED))
    monkeypatch.setenv("MCP_PRIVATE_KEY_FILE", str(tmp_path / "private.pem"))

    assert "scripts.mint_token" in failure(RUN, capsys)
    assert list(tmp_path.iterdir()) == []


def test_a_replay_without_its_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert "The file cannot be read." in failure(["replay", str(tmp_path / "none.json")], capsys)


KEY = "AQ.fake-but-it-looks-real-0123456789-the-end-of-it"


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"MODE": "replay"}, "ALLOW_LIVE_LLM"),
        ({"API_PORT": "ninety"}, "API_PORT"),
        ({"MODE": "fast"}, "MODE"),
    ],
)
def test_a_bad_setting_is_named_without_any_value(
    changes: dict[str, str], named: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in ({"GEMINI_API_KEY": KEY} | changes).items():
        monkeypatch.setenv(name, value)

    said = failure(RUN, capsys)

    assert named in said
    assert not [word for word in (KEY[-10:], "ninety", "fast") if word in said]


def test_an_error_about_the_settings_quotes_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("MODE", "replay")

    with pytest.raises(ValidationError) as caught:
        get_settings()

    assert KEY[-10:] not in str(caught.value)


def test_what_is_to_be_copied_is_not_wrapped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = Path("C:/a folder with spaces") / "/".join(["and a long name"] * 12)
    monkeypatch.setenv("SNAPSHOT_DIR", str(folder))

    assert main(RUN) == 1
    assert f"    {folder}" in capsys.readouterr().err.splitlines()

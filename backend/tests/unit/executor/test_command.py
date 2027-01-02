"""The command: its settings, what it says and what it refuses."""

import ast
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from shop_control.shop import Shop

import copilot.executor
from copilot.core.database_logins import DatabaseLogin, password_file
from copilot.engine.actions import ActionType, Outcome
from copilot.engine.telemetry.health import HealthState
from copilot.executor import cli
from copilot.executor.cli import main
from copilot.executor.errors import LoginMissingError
from copilot.executor.messages import DESCRIPTIONS, REASONS, ExecutorMessages
from copilot.executor.settings import ExecutorSettings
from copilot.executor.shop import DockerShop
from copilot.executor.wiring import Parts
from tests.unit.executor.fakes import (
    NOW,
    FakeJournal,
    FakeShop,
    always,
    proposal,
    state_after,
    state_before,
)


async def _no_alert() -> bool | None:
    return None


def parts(
    kind: ActionType, state: HealthState = HealthState.UNHEALTHY
) -> tuple[Parts, FakeJournal, FakeShop]:
    wanted = proposal(kind)
    journal, shop = FakeJournal(wanted), FakeShop(state_before(wanted), state_after(wanted))
    return Parts(journal, shop, always(state).at, _no_alert, lambda: NOW), journal, shop


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        (ActionType.ROLLBACK_SERVICE, "Would roll payments back from bbbbbbbbbbbb to aaaaaaaaaaaa."),
        (ActionType.RESTORE_SETTING, "Would set REDIS_URL of orders back to redis://good:6379/0."),
        (ActionType.RESET_CONNECTION, "Would make the connections to payments-upstream:18103 normal again."),
        (ActionType.RESTART_SERVICE, "Would restart inventory."),
    ],
)
async def test_a_dry_run_says_what_would_be_done_and_does_nothing(kind: ActionType, text: str) -> None:
    dry, journal, shop = parts(kind)

    assert await dry.preview() == text
    assert not shop.applied
    assert not journal.claimed + journal.outcomes
    assert (journal.beats, journal.closed) == (0, 0)


async def test_a_dry_run_says_why_nothing_would_be_done() -> None:
    dry, journal, _ = parts(ActionType.RESTART_SERVICE, HealthState.HEALTHY)

    assert await dry.preview() == "Would not restart inventory: the shop is healthy already."
    assert not journal.outcomes

    journal.approved.clear()
    assert await dry.preview() == ExecutorMessages.NOTHING_APPROVED


def test_the_executor_knows_only_its_own_login_and_reads_no_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = uuid4().hex
    password_file(tmp_path, DatabaseLogin.EXECUTOR).write_text(kept, encoding="utf-8")
    (tmp_path / ".env").write_text("PROMETHEUS_URL=http://wrong:1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_LOGIN_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://copilot:copilot@127.0.0.1:5433/copilot")
    monkeypatch.setenv("GEMINI_API_KEY", "not-for-the-executor")

    settings = ExecutorSettings()

    assert str(settings.database_url).startswith(f"postgresql+asyncpg://copilot_executor:{kept}@")
    assert str(settings.prometheus_url) == "http://127.0.0.1:9090/"
    assert ExecutorSettings.model_config["env_file"] is None
    assert not [name for name in ExecutorSettings.model_fields if "key" in name]


def test_without_a_login_it_does_not_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(LoginMissingError):
        _ = ExecutorSettings().database_url
    monkeypatch.setattr(DockerShop, "connect", lambda *_: object())

    assert main([]) == 1
    assert "setup_database_logins.py" in capsys.readouterr().err


def test_a_wrong_setting_is_named_and_not_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROMETHEUS_URL", "hidden-value")

    assert main([]) == 1
    said = capsys.readouterr().err
    assert "PROMETHEUS_URL" in said
    assert "hidden-value" not in said


def test_every_action_and_refusal_has_a_text() -> None:
    assert set(DESCRIPTIONS) == set(ActionType) - {ActionType.NO_ACTION}
    assert set(REASONS) == {outcome for outcome in Outcome if outcome.value.startswith("refused")}


def test_no_text_of_the_executor_names_a_proxy() -> None:
    folder = Path(copilot.executor.__file__).parent
    texts = [
        node.value
        for path in folder.glob("*.py")
        for node in ast.walk(_without_docstrings(ast.parse(path.read_text(encoding="utf-8"))))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]

    assert texts
    assert not [text for text in texts if "prox" in text.lower() or "toxi" in text.lower()]


def _without_docstrings(tree: ast.Module) -> ast.Module:
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            node.body = [part for part in node.body if not isinstance(part, ast.Expr)] or [ast.Pass()]
    return tree


def test_a_second_executor_does_not_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    @asynccontextmanager
    async def connected(*_: object) -> AsyncIterator[Parts]:
        yield parts(ActionType.RESTART_SERVICE)[0]

    shop = DockerShop(cast(Shop, SimpleNamespace(control=SimpleNamespace(path=tmp_path))))
    monkeypatch.setattr(DockerShop, "connect", lambda *_: shop)
    monkeypatch.setattr(cli, "connected", connected)

    with shop.only_one():
        assert main([]) == 1

    assert ExecutorMessages.ALREADY_RUNNING.text in capsys.readouterr().err

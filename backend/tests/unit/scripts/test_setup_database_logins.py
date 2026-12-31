"""The parts of the set-up command that need no database, and what a user sees."""

import base64
import re
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import make_url

from copilot.core.config import LOCAL_DATABASE_URL, get_settings
from copilot.core.database_logins import DatabaseLogin, database_url
from copilot.core.paths import DATABASE_LOGIN_DIR
from scripts import setup_database_logins
from scripts.check_image_contents import PROTECTED
from scripts.check_infra_configs import REPO_ROOT
from scripts.check_no_ground_truth_mounts import find_ground_truth_mounts
from scripts.setup_database_logins import compose_env, main, scram_verifier

NAMES = {login: login.value for login in DatabaseLogin}
PASSWORDS = {name: f"pw-of-{name}" for name in ("copilot", *NAMES.values())}
COMPOSE = (REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8")


def test_the_verifier_is_the_one_of_the_standard() -> None:
    """The example of RFC 7677, whose server signature starts from this server key."""
    salt = "W22ZaJ0SNY7soEsUEjb6gQ=="

    verifier = scram_verifier("pencil", base64.b64decode(salt))

    assert verifier == (
        f"SCRAM-SHA-256$4096:{salt}$WG5d8oPm3OtcPnkdi4Uo7BkeZkBFzpcXkuLmtbsT4qY=:"
        "wfPLwcE6nTWhTAmQ7tl2KeoiWGPlZqQxSrmfPwDl2dU="
    )


def test_compose_gets_a_url_for_every_container() -> None:
    values = dict(line.split("=", 1) for line in compose_env("copilot", NAMES, PASSWORDS).splitlines())

    urls = {name: make_url(value) for name, value in values.items() if name.endswith("_URL")}
    assert {name: url.username for name, url in urls.items()} == {
        "COPILOT_OWNER_DATABASE_URL": "copilot",
        "COPILOT_API_DATABASE_URL": "copilot_api",
        "COPILOT_WORKER_DATABASE_URL": "copilot_worker",
        "MCP_DATABASE_URL": "copilot_mcp",
    }
    assert all(url.password == PASSWORDS[url.username or ""] for url in urls.values())
    assert values["COPILOT_OWNER_PASSWORD"] == PASSWORDS["copilot"]
    # The executor runs outside of compose, so no container gets its password.
    assert PASSWORDS["copilot_executor"] not in str(values)


def test_before_the_set_up_compose_uses_the_first_password() -> None:
    first = LOCAL_DATABASE_URL.replace("127.0.0.1:5433", "postgres:5432")

    for name in ("COPILOT_OWNER_DATABASE_URL", "COPILOT_API_DATABASE_URL", "MCP_DATABASE_URL"):
        assert f"${{{name}:-{first}}}" in COMPOSE
    assert "${COPILOT_OWNER_PASSWORD:-copilot}" in COMPOSE


def test_no_image_and_no_container_gets_the_folder(tmp_path: Path) -> None:
    assert DATABASE_LOGIN_DIR in PROTECTED
    compose = tmp_path / "infra" / "compose.yaml"
    compose.parent.mkdir()
    for body in (
        'volumes: ["../data/database-logins:/x:ro"]',
        "env_file: ../data/database-logins/compose.env",
    ):
        compose.write_text(f"services:\n  api:\n    {body}\n", encoding="utf-8")
        assert "exposes data/database-logins" in str(find_ground_truth_mounts(compose, tmp_path))


def test_git_and_docker_ignore_the_folder() -> None:
    assert "/data/" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "data/" in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()


def test_no_password_is_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake(url: object, folder: Path, logins: object) -> None:
        return None

    monkeypatch.setattr(setup_database_logins, "set_up", fake)
    monkeypatch.setenv("DATABASE_LOGIN_DIR", str(tmp_path))
    kept, given = uuid4().hex, uuid4().hex
    (tmp_path / "copilot.password").write_text(f"{kept}\n", encoding="utf-8")

    assert main([]) == 0
    assert "DATABASE_URL is set" not in capsys.readouterr().out

    monkeypatch.setenv("DATABASE_URL", database_url("copilot", given, "127.0.0.1:1"))
    get_settings.cache_clear()
    assert main([]) == 0
    shown = capsys.readouterr()
    assert "DATABASE_URL is set" in shown.out
    assert not re.search(f"{kept}|{given}", shown.out + shown.err)


def test_a_database_that_is_off_is_named_without_its_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    given = uuid4().hex
    monkeypatch.setenv("DATABASE_LOGIN_DIR", str(tmp_path / "logins"))
    monkeypatch.setenv("DATABASE_URL", database_url("copilot", given, "127.0.0.1:1"))

    assert main([]) == 1

    shown = capsys.readouterr()
    assert "127.0.0.1:1 does not answer" in shown.err
    assert given not in shown.out + shown.err
    assert not list((tmp_path / "logins").glob("*.password"))

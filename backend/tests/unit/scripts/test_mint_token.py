import subprocess
from pathlib import Path

import pytest

from copilot.core.config import BACKEND_ROOT, Settings, get_settings
from copilot.core.paths import MCP_KEY_DIR, MCP_PUBLIC_KEY_DIR, path_parts
from copilot.engine.mcp_server.auth import JwtVerifier, load_public_key
from scripts.check_image_contents import is_excluded
from scripts.mint_token import main

REPO_ROOT = BACKEND_ROOT.parent
INCIDENT_SCOPE = "snapshot:inc-20261225T190000Z-313dd0"


@pytest.fixture(autouse=True)
def key_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MCP_PRIVATE_KEY_FILE", str(tmp_path / "private.pem"))
    monkeypatch.setenv("MCP_PUBLIC_KEY_FILE", str(tmp_path / "public.pem"))
    get_settings.cache_clear()
    return tmp_path


async def test_prints_only_a_token_the_server_accepts(
    key_files: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--role", "external", "--scope", INCIDENT_SCOPE, "--minutes", "5"]) == 0
    printed = capsys.readouterr()
    assert printed.err == ""
    assert len(printed.out.split()) == 1
    verified = await JwtVerifier(load_public_key(key_files / "public.pem")).verify_token(printed.out.strip())
    assert verified is not None
    assert verified.claims is not None
    claims = verified.claims
    assert (claims["role"], claims["scope"], claims["exp"] - claims["iat"]) == (
        "external",
        INCIDENT_SCOPE,
        300,
    )


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--role", "admin"],
        ["--role", "agent", "--minutes", "61"],
        ["--role", "agent", "--minutes", "0"],
        ["--role", "agent", "--scope", "snapshot:../../evals"],
        ["--role", "agent", "--subject", "a b"],
    ],
)
def test_bad_arguments_create_no_key(key_files: Path, arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(arguments)
    assert exit_.value.code == 2
    assert list(key_files.iterdir()) == []


def test_unusable_key_prints_no_token(key_files: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (key_files / "private.pem").write_text("no key", encoding="utf-8")
    assert main(["--role", "agent"]) == 1
    assert capsys.readouterr().out == ""


def test_keys_can_reach_neither_git_nor_an_image(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_PRIVATE_KEY_FILE")
    monkeypatch.delenv("MCP_PUBLIC_KEY_FILE")
    settings = Settings()
    assert settings.mcp_private_key_file.as_posix().endswith(f"{MCP_KEY_DIR}/private.pem")
    assert settings.mcp_public_key_file.as_posix().endswith(f"{MCP_PUBLIC_KEY_DIR}/public.pem")
    for name in (f"{MCP_KEY_DIR}/private.pem", f"{MCP_PUBLIC_KEY_DIR}/public.pem", "backend/private.pem"):
        command = ["git", "check-ignore", "-q", name]
        ignored = subprocess.run(command, cwd=REPO_ROOT, check=False)  # noqa: S603  # fixed command
        assert ignored.returncode == 0
        ignore_text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
        assert is_excluded(ignore_text, path_parts(Path(name)))

"""Key files: what a first start without them leaves behind, and who can read the public one."""

from pathlib import Path

import pytest

from copilot.engine.mcp_server.auth import ensure_key_pair, load_public_key
from copilot.engine.mcp_server.errors import KeyFileError


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "private.pem", tmp_path / "public" / "public.pem"


def test_an_empty_folder_in_place_of_the_public_key_is_replaced(tmp_path: Path) -> None:
    signing, verifying = _paths(tmp_path)
    verifying.mkdir(parents=True)  # what Docker makes of a missing file it is told to mount

    ensure_key_pair(signing, verifying)

    load_public_key(verifying)


def test_a_folder_with_content_is_never_removed(tmp_path: Path) -> None:
    signing, verifying = _paths(tmp_path)
    verifying.mkdir(parents=True)
    (verifying / "kept").write_text("x", encoding="utf-8")

    with pytest.raises(KeyFileError, match=r"public\.pem"):
        ensure_key_pair(signing, verifying)

    assert (verifying / "kept").exists()


def test_only_the_public_key_is_made_readable_by_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[tuple[str, int]] = []
    monkeypatch.setattr(Path, "chmod", lambda self, mode, **_: modes.append((self.name, mode)))
    signing, verifying = _paths(tmp_path)

    ensure_key_pair(signing, verifying)

    assert modes == [("public.pem", 0o644)]


def test_a_missing_public_key_names_the_command_that_creates_it(tmp_path: Path) -> None:
    with pytest.raises(KeyFileError, match=r"scripts/mint_token\.py"):
        load_public_key(tmp_path / "public.pem")

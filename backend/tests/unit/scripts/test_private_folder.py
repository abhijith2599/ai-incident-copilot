"""Nobody but its user gets at the folder with the passwords. The rights are the real ones of this system."""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.private_folder import OpenFolderError, ensure_private_folder, is_private


def open_to_others(path: Path) -> None:
    if sys.platform == "win32":
        everybody = "*S-1-5-11:(OI)(CI)(M)" if path.is_dir() else "*S-1-5-11:(M)"
        subprocess.run(["icacls", str(path), "/grant", everybody], check=True, capture_output=True)  # noqa: S603, S607  fixed
    else:
        path.chmod(0o777)


def test_a_new_folder_is_closed_whatever_the_one_above_allows(tmp_path: Path) -> None:
    open_to_others(tmp_path)
    folder = tmp_path / "it's data" / "logins"

    ensure_private_folder(folder)
    (folder / "x.password").touch(mode=0o600)

    assert is_private(folder)
    assert not is_private(tmp_path)
    ensure_private_folder(folder)


@pytest.mark.parametrize("name", [".", "x.password"])
def test_an_open_folder_or_file_is_refused_and_left_alone(tmp_path: Path, name: str) -> None:
    folder = tmp_path / "logins"
    ensure_private_folder(folder)
    (folder / "x.password").touch(mode=0o600)
    open_to_others(folder / name)

    with pytest.raises(OpenFolderError, match="can read or change") as caught:
        ensure_private_folder(folder)

    assert not is_private(folder)
    # The command of the text closes it.
    fix = next(line.strip() for line in str(caught.value).splitlines() if line.startswith("    "))
    subprocess.run(fix, shell=True, check=True, capture_output=True)  # noqa: S602  our own text
    ensure_private_folder(folder)


def test_a_file_in_place_of_the_folder_is_no_folder(tmp_path: Path) -> None:
    (tmp_path / "logins").touch()

    with pytest.raises(FileExistsError):
        ensure_private_folder(tmp_path / "logins")

"""A folder that only its user can read, change or replace files in, on Windows and elsewhere."""

import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final

_PRIVATE: Final = 0o700
_TIMEOUT_S: Final = 60
# Prints the owner and everybody with a right, one line per file. SIDs, because names are translated.
_LIST_RIGHTS: Final = """$ErrorActionPreference = 'Stop'
$sid = [Security.Principal.SecurityIdentifier]
[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$folder = Get-Item -LiteralPath '{folder}' -Force
@($folder) + @(Get-ChildItem -LiteralPath $folder.FullName -Force -Recurse) | ForEach-Object {{
    $acl = $_.GetAccessControl('Access, Owner')
    $allowed = $acl.GetAccessRules($true, $true, $sid) | Where-Object AccessControlType -eq 'Allow'
    (@($acl.GetOwner($sid).Value) + @($allowed.IdentityReference.Value)) -join ' '
}}"""
_SYSTEM: Final = "S-1-5-18"
_ADMINISTRATORS: Final = "S-1-5-32-544"
_OWNER_RIGHTS: Final = "S-1-3-4"
# The first part removes rights that were given one by one, the second those of the folder above.
FIX_WINDOWS: Final = (
    'icacls "{folder}" /reset /T && '
    'icacls "{folder}" /inheritance:r /grant:r "%USERDOMAIN%\\%USERNAME%:(OI)(CI)F" /T'
)
FIX_OTHER: Final = 'chmod -R go-rwx "{folder}"'
OPEN: Final = """Other accounts of this computer can read or change {folder}, or it belongs to one of them.
Nothing was changed. Close it, on Windows in cmd.exe, and run this command again:
    {fix}
If somebody may have read the passwords, delete the files of the four copilot_* logins before that."""


class OpenFolderError(Exception):
    """Somebody else can get at the folder; the text says how to close it."""


def ensure_private_folder(folder: Path) -> None:
    """Create the folder for its user alone, or make sure that it is like that.

    An open one is refused and not repaired in silence: its content may be known, or somebody else's.

    Raises:
        OpenFolderError: See its text.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exactly this mode: Python then sets the rights on Windows too, and nothing is inherited.
        folder.mkdir(mode=_PRIVATE)
    except FileExistsError:
        if not folder.is_dir():
            raise
    if not is_private(folder):
        fix = FIX_WINDOWS if sys.platform == "win32" else FIX_OTHER
        raise OpenFolderError(OPEN.format(folder=folder, fix=fix.format(folder=folder)))


if sys.platform == "win32":

    def is_private(folder: Path) -> bool:
        """Whether only the user, administrators and the system have rights to it and to what is in it."""
        me, *entries = _rights(folder)
        owners = {me, _SYSTEM, _ADMINISTRATORS}
        for entry in entries:
            owner, *allowed = entry.split()
            if owner not in owners or not owners.union({_OWNER_RIGHTS}).issuperset(allowed):
                return False
        return bool(entries)

    def _rights(folder: Path) -> list[str]:
        script = _LIST_RIGHTS.format(folder=str(folder).replace("'", "''"))
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
        done = subprocess.run(  # noqa: S603  a fixed script; the path is quoted
            command, capture_output=True, text=True, timeout=_TIMEOUT_S, check=False
        )
        lines = done.stdout.split("\n") if done.returncode == 0 else []
        found = [line.strip() for line in lines if line.strip()]
        if not found:
            raise OSError("the rights of the folder cannot be read")
        return found

else:

    def is_private(folder: Path) -> bool:
        """Whether only the user has rights to it and to what is in it."""
        others = stat.S_IRWXG | stat.S_IRWXO
        states = [path.lstat() for path in _with_content(folder)]
        return all(state.st_uid == os.getuid() and not state.st_mode & others for state in states)

    def _with_content(folder: Path) -> Iterator[Path]:
        yield folder
        yield from folder.rglob("*")

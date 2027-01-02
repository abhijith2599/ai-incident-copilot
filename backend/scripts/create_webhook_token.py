"""Make the token with which Alertmanager calls the webhook of the api.

Usage: uv run --directory backend python -m scripts.create_webhook_token [--replace]
It is kept in data/webhook-token/ and not printed. Both sides read the file for every call, so nothing has to
be restarted. Exit codes: 0 there is a token, 1 not made.
"""

import argparse
import secrets
import sys
from collections.abc import Sequence
from typing import Final

from copilot.core.config import get_settings
from scripts.private_folder import OpenFolderError, ensure_private_folder
from scripts.setup_database_logins import write_secret

MADE: Final = "Alertmanager and the api use the token in {file} from now on."
KEPT: Final = "There is a token already, in {file}. Use --replace to make a new one."


def main(argv: Sequence[str]) -> int:
    """Make the token unless there is one; return the process exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--replace", action="store_true", help="make a new token also if there is one")
    args = parser.parse_args(argv)
    file = get_settings().webhook_token_file
    try:
        ensure_private_folder(file.parent)
        if file.exists() and not args.replace:
            print(KEPT.format(file=file))
            return 0
        write_secret(file, f"{secrets.token_urlsafe(32)}\n")
    except (OpenFolderError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(MADE.format(file=file))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

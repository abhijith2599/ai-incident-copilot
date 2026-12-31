"""Create, list and revoke the tokens of the api, with the login of the database's owner.

uv run python scripts/api_token.py create --name laptop --role responder   # prints the token once
uv run python scripts/api_token.py list
uv run python scripts/api_token.py revoke --name laptop
"""

import argparse
import asyncio
import re
import sys
from datetime import timedelta

from copilot.core.config import get_settings
from copilot.core.db import create_database, transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import configure_logging
from copilot.engine.actions import PERSON_PATTERN
from copilot.features.access import ApiRole
from copilot.features.access.constants import DEFAULT_TOKEN_DAYS, MAX_TOKEN_DAYS
from copilot.features.access.service import create_token, list_tokens, revoke_token


def _name(value: str) -> str:
    if not re.fullmatch(PERSON_PATTERN, value):
        raise argparse.ArgumentTypeError("use up to 64 letters, digits and . _ : -")
    return value


def _days(value: str) -> int:
    days = int(value)
    if not 1 <= days <= MAX_TOKEN_DAYS:
        raise argparse.ArgumentTypeError(f"between 1 and {MAX_TOKEN_DAYS}")
    return days


def parse(arguments: list[str]) -> argparse.Namespace:
    """The command and its values."""
    parser = argparse.ArgumentParser(description="Tokens of the api.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="make a token and print it once")
    create.add_argument("--name", type=_name, required=True, help="stands in every decision")
    create.add_argument("--role", type=ApiRole, choices=list(ApiRole), required=True)
    create.add_argument("--days", type=_days, default=DEFAULT_TOKEN_DAYS)
    commands.add_parser("list", help="names, roles and expiry")
    commands.add_parser("revoke", help="end a token now").add_argument("--name", type=_name, required=True)
    return parser.parse_args(arguments)


async def run(arguments: argparse.Namespace) -> int:
    """Carry out one command; the exit code."""
    database = create_database(get_settings())
    try:
        async with transaction(database.sessions) as session:
            if arguments.command == "create":
                lifetime = timedelta(days=arguments.days)
                made = await create_token(session, arguments.name, arguments.role, lifetime)
                lines = [made.secret, f"Valid until {made.expires_at:%Y-%m-%d %H:%M} UTC. Shown only now."]
            elif arguments.command == "list":
                lines = [
                    f"{token.name}  {token.role}  expires {token.expires_at:%Y-%m-%d %H:%M}"
                    f"{'  revoked' if token.revoked_at else ''}"
                    for token in await list_tokens(session)
                ]
            elif await revoke_token(session, arguments.name):
                lines = [f"Revoked {arguments.name}."]
            else:
                raise ValueError(f"no token named {arguments.name} to revoke")
    except (ValueError, DatabaseLostError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        await database.close()
    # After the commit: a token that was not stored must not be shown.
    print("\n".join(lines))
    return 0


def main() -> None:
    """Entry point."""
    arguments = parse(sys.argv[1:])
    configure_logging(get_settings(), "api-token", stream=sys.stderr)
    sys.exit(asyncio.run(run(arguments)))


if __name__ == "__main__":
    main()

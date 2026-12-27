"""Mint a short-lived token for the MCP tool server and print it, and nothing else, to stdout.

The key pair is created on first use. Exit codes: 0 token printed, 1 key files unusable, 2 bad arguments.
"""

import argparse
import sys
from datetime import timedelta
from typing import Final
from uuid import UUID, uuid4

from pydantic import ValidationError

from copilot.core.config import get_settings
from copilot.engine.mcp_server.auth import ensure_key_pair, mint_token
from copilot.engine.mcp_server.contracts import LIVE_SCOPE, MAX_JWT_LIFETIME, Caller, Role
from copilot.engine.mcp_server.errors import KeyFileError

MAX_MINUTES: Final = int(MAX_JWT_LIFETIME / timedelta(minutes=1))
EXIT_FAILED: Final = 1


def build_parser() -> argparse.ArgumentParser:
    """The command line of the token command."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--role", required=True, choices=[role.value for role in Role])
    parser.add_argument(
        "--scope", default=LIVE_SCOPE, help="live (default) or snapshot:<incident id>: the data it can read"
    )
    parser.add_argument("--subject", help="name in the audit log and for the rate limit (default: the role)")
    parser.add_argument("--run-id", type=UUID, help="agent run the calls belong to")
    parser.add_argument(
        "--minutes",
        type=int,
        default=MAX_MINUTES,
        choices=range(1, MAX_MINUTES + 1),
        metavar=f"1-{MAX_MINUTES}",
        help="lifetime (default %(default)s)",
    )
    return parser


def main(argv: list[str]) -> int:
    """Mint one token from the command line; return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        caller = Caller(
            subject=args.subject or args.role,
            role=args.role,
            scope=args.scope,
            jti=uuid4().hex,
            run_id=args.run_id,
        )
    except ValidationError as exc:
        parser.error("; ".join(f"{error['loc'][0]}: {error['msg']}" for error in exc.errors()))
    settings = get_settings()
    try:
        key = ensure_key_pair(settings.mcp_private_key_file, settings.mcp_public_key_file)
    except (KeyFileError, OSError) as exc:
        print(f"no token: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(mint_token(key, caller, timedelta(minutes=args.minutes)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

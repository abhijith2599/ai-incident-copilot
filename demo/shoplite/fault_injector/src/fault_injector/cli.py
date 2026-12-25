"""Command line: `python -m fault_injector inject|clear|status`."""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from fault_injector import injector
from fault_injector.compose import ComposeRunner
from fault_injector.constants import RUNTIME_ENV_FILE, FaultId
from fault_injector.errors import InjectorError, OpenIncidentError
from fault_injector.faults.base import FaultContext
from fault_injector.faults.registry import get_fault
from fault_injector.incident import format_utc
from fault_injector.interrupts import interrupt_on_terminate
from fault_injector.paths import find_repo_root
from fault_injector.runtime_env import RuntimeEnv
from fault_injector.stack import Stack
from fault_injector.toxiproxy import ToxiproxyClient

EXIT_OK = 0
EXIT_FAILED = 1
# Also argparse's code for wrong usage.
EXIT_REFUSED = 2


def build_context(root: Path, env_files: Sequence[Path]) -> FaultContext:
    """Connect to the local stack."""
    runtime_env = RuntimeEnv(root / RUNTIME_ENV_FILE)
    return FaultContext(
        compose=ComposeRunner(root, runtime_env, env_files),
        toxiproxy=ToxiproxyClient(),
        runtime_env=runtime_env,
        stack=Stack(),
        now=lambda: datetime.now(UTC),
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fault_injector", description=__doc__)
    parser.add_argument("--repo-root", type=Path, help="default: the checkout the current folder is in")
    parser.add_argument(
        "--env-file",
        type=Path,
        action="append",
        default=[],
        help="env file the stack was started with, if any; repeatable",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inject = commands.add_parser("inject", help="inject one fault into a healthy stack")
    inject.add_argument("fault_id", type=FaultId, choices=list(FaultId))
    inject.add_argument("--variation", type=int, required=True)
    inject.add_argument("--json", action="store_true", help="print the result as JSON")
    commands.add_parser("clear", help="undo every fault, confirm the recovery, close the incident")
    commands.add_parser("status", help="show open incidents and problems; changes nothing")
    return parser


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "inject":
        valid = get_fault(args.fault_id).variations
        if args.variation not in valid:
            parser.error(f"--variation must be one of {', '.join(map(str, valid))}")
    return args


def _inject(args: argparse.Namespace, root: Path, ctx: FaultContext) -> int:
    truth = injector.inject(root, ctx, get_fault(args.fault_id), args.variation)
    result = {"incident_id": truth.incident_id, "started_at": format_utc(truth.started_at)}
    print(json.dumps(result) if args.json else " ".join(f"{key}={value}" for key, value in result.items()))
    return EXIT_OK


def _clear(root: Path, ctx: FaultContext) -> int:
    closed = injector.clear(root, ctx)
    print(f"healthy; closed: {', '.join(closed) or 'none'}")
    return EXIT_OK


def _status(root: Path, ctx: FaultContext) -> int:
    state = injector.status(root, ctx)
    print(f"open incidents: {', '.join(state.open_incidents) or 'none'}")
    print(f"problems: {', '.join(state.problems) or 'none'}")
    return EXIT_OK


def _run(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve() if args.repo_root else find_repo_root(Path.cwd())
    ctx = build_context(root, [path.resolve() for path in args.env_file])
    if args.command == "inject":
        return _inject(args, root, ctx)
    return _clear(root, ctx) if args.command == "clear" else _status(root, ctx)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; return the process exit code."""
    args = _parse(argv)
    interrupt_on_terminate()
    try:
        return _run(args)
    except OpenIncidentError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except InjectorError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print("interrupted; an unfinished inject was rolled back (check with `status`)", file=sys.stderr)
        return EXIT_FAILED

"""Command line: `python -m fault_injector setup|inject|clear|release|restart|record|status`."""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from fault_injector import injector, releases
from fault_injector.breaking import BreakingChanges
from fault_injector.constants import BREAKING_CHANGES_NAME, FaultId
from fault_injector.deploy_repo import DeployRepo
from fault_injector.deployer import Deployer
from fault_injector.errors import InjectorError, RefusedError
from fault_injector.faults.base import FaultContext
from fault_injector.faults.registry import get_fault
from fault_injector.injector import Workspace
from fault_injector.paths import state_dir
from fault_injector.recording.awake import stay_awake
from fault_injector.recording.exporter import Exporter
from fault_injector.recording.host import HostMonitor
from fault_injector.recording.journal import Journal
from fault_injector.recording.odd_orders import order_from_load
from fault_injector.recording.quiet import QuietCheck
from fault_injector.recording.recorder import Recorder, journal_dir
from fault_injector.recording.schedule import Case
from fault_injector.recording.telemetry import Telemetry
from fault_injector.shopper import Shopper
from fault_injector.stack import Stack
from fault_injector.toxiproxy import ToxiproxyClient
from shop_control.compose import ComposeRunner, load_container, run_docker
from shop_control.constants import Service
from shop_control.deploy_log import DeployRecord
from shop_control.interrupts import interrupt_on_terminate
from shop_control.paths import deploy_repo_dir, find_repo_root
from shop_control.times import format_utc

EXIT_OK = 0
EXIT_FAILED = 1
# Also argparse's code for wrong usage.
EXIT_REFUSED = 2


def _now() -> datetime:
    return datetime.now(UTC)


def build_context(workspace: Workspace, env_files: Sequence[Path]) -> FaultContext:
    """Connect to the local stack."""
    runtime_env = workspace.control.runtime_env
    compose = ComposeRunner(workspace.root, runtime_env, env_files)
    return FaultContext(
        compose=compose,
        toxiproxy=ToxiproxyClient(workspace.control.proxy_token),
        runtime_env=runtime_env,
        stack=Stack(Shopper(load_container, run_docker)),
        deployer=Deployer(DeployRepo(deploy_repo_dir(workspace.root)), compose, runtime_env, _now),
        breaking=BreakingChanges(workspace.state_dir / BREAKING_CHANGES_NAME),
        now=_now,
    )


def build_recorder(workspace: Workspace, ctx: FaultContext) -> Recorder:
    """Connect to the telemetry backends as well."""
    telemetry = Telemetry()
    return Recorder(
        workspace=workspace,
        ctx=ctx,
        telemetry=telemetry,
        exporter=Exporter(workspace.root),
        quiet=QuietCheck(workspace, ctx, telemetry, load_container),
        journal=Journal(journal_dir(workspace)),
        host=HostMonitor(),
        order=order_from_load(load_container, run_docker),
        report=lambda text: print(f"{format_utc(_now())} {text}", flush=True),
    )


def _case(text: str) -> Case:
    try:
        return Case.parse(text)
    except (ValueError, KeyError) as exc:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a usable fault:variation:seed[:text] ({exc})"
        ) from exc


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
    commands.add_parser("setup", help="create or update the release history and deploy it; repeatable")
    release = commands.add_parser("release", help="ship an ordinary, harmless change of one service")
    release.add_argument("service", type=Service, choices=list(Service))
    restart = commands.add_parser("restart", help="start one service again with the settings it has")
    restart.add_argument("service", type=Service, choices=list(Service))
    record = commands.add_parser("record", help="record faults as snapshots, unattended; repeat it to resume")
    record.add_argument("cases", type=_case, nargs="+", metavar="fault:variation:seed[:text]")
    record.add_argument("--attempts", type=int, default=2, help="per case (default %(default)s)")
    record.add_argument("--public", action="store_true", help="the answers will be public: never score them")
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


def _inject(args: argparse.Namespace, workspace: Workspace, ctx: FaultContext) -> int:
    truth = injector.inject(workspace, ctx, get_fault(args.fault_id), args.variation)
    result = {"incident_id": truth.incident_id, "started_at": format_utc(truth.started_at)}
    print(json.dumps(result) if args.json else " ".join(f"{key}={value}" for key, value in result.items()))
    return EXIT_OK


def _clear(workspace: Workspace, ctx: FaultContext) -> int:
    result = injector.clear(workspace, ctx)
    print(f"healthy; closed: {', '.join(result.closed) or 'none'}")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if result.unreadable:
        raise InjectorError(f"{'; '.join(result.unreadable)}. Fix or delete it, then run `clear` again")
    return EXIT_OK


def _status(workspace: Workspace, ctx: FaultContext) -> int:
    state = injector.status(workspace, ctx)
    print(f"open incidents: {', '.join(state.open_incidents) or 'none'}")
    print(f"problems: {', '.join(state.problems) or 'none'}")
    return EXIT_OK


def _print_deploys(records: Sequence[DeployRecord]) -> int:
    for record in records:
        print(f"deployed {record.service} {record.image} at {format_utc(record.deployed_at)}")
    if not records:
        print("nothing to deploy")
    return EXIT_OK


def _record(args: argparse.Namespace, workspace: Workspace, ctx: FaultContext) -> int:
    recorder = replace(build_recorder(workspace, ctx), is_public=args.public)
    with stay_awake():
        missing = [case.name for case in args.cases if not recorder.record(case, args.attempts)]
    if missing:
        raise InjectorError(f"not recorded: {', '.join(missing)}")
    return EXIT_OK


def _change(args: argparse.Namespace, workspace: Workspace, ctx: FaultContext) -> int:
    if args.command == "setup":
        return _print_deploys(releases.set_up(workspace, ctx))
    if args.command == "release":
        return _print_deploys([releases.release(ctx, args.service)])
    if args.command == "restart":
        print(f"restarted {args.service} at {format_utc(releases.restart(ctx, args.service))}")
        return EXIT_OK
    if args.command == "record":
        return _record(args, workspace, ctx)
    return _inject(args, workspace, ctx) if args.command == "inject" else _clear(workspace, ctx)


def _run(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve() if args.repo_root else find_repo_root(Path.cwd())
    workspace = Workspace(root, state_dir(root))
    ctx = build_context(workspace, [path.resolve() for path in args.env_file])
    if args.command == "status":
        return _status(workspace, ctx)
    with workspace.control.lock():
        return _change(args, workspace, ctx)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; return the process exit code."""
    args = _parse(argv)
    interrupt_on_terminate()
    try:
        return _run(args)
    except RefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except InjectorError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print("interrupted; an unfinished inject was rolled back (check with `status`)", file=sys.stderr)
        return EXIT_FAILED

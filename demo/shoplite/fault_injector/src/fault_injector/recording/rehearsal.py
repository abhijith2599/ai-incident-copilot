"""Building the images of a recording before its quiet period.

A build keeps a laptop busy for half a minute, which slows the shop down right before a deploy. Docker caches
layers by content, so building the same files early makes the real builds instant.
"""

import shutil
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

from fault_injector.constants import DecoyKind
from fault_injector.deploy_repo import DeployRepo
from fault_injector.deployer import Deployer
from fault_injector.faults.bad_deploy import DeployVariation, commit_breaking_change
from fault_injector.recording.schedule import Case, plan_case
from shop_control.constants import Service

REHEARSAL_TAG: Final = "next"


def _commits(case: Case) -> list[tuple[Service, Callable[[Deployer], str]]]:
    """Return what will be committed, in the order in which the recording does it."""
    steps: list[tuple[int, Service, Callable[[Deployer], str]]] = [
        (decoy.offset_s, decoy.service, partial(Deployer.commit_change, service=decoy.service))
        for decoy in plan_case(case)
        if decoy.kind is DecoyKind.RELEASE
    ]
    chosen = case.fault.variations[case.variation]
    if isinstance(chosen, DeployVariation):
        breaking = partial(commit_breaking_change, variation=case.variation, announce=_ignore)
        steps.append((0, chosen.service, breaking))
    return [(service, commit) for _, service, commit in sorted(steps, key=lambda step: step[0])]


def _ignore(_sha: str) -> None:
    """The copy is thrown away, so nothing in it needs undoing."""


def build_ahead(case: Case, deployer: Deployer) -> None:
    """Make every commit of the case in a throwaway copy of the release history and build its image.

    `deployer` must pick at random exactly as the recording will.
    """
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / "repo"
        shutil.copytree(deployer.repo.path, copy)
        rehearsal = replace(deployer, repo=DeployRepo(copy))
        for service, commit in _commits(case):
            rehearsal.build(service, commit(rehearsal), f"shoplite-{service}:{REHEARSAL_TAG}")

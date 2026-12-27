import ast
import random
import re
from dataclasses import replace
from pathlib import Path

import pytest

from fault_injector.changes import CHANGES, MESSAGES, OrdinaryChange
from fault_injector.constants import Service
from fault_injector.deploy_repo import RELEASE_PREFIX, DeployRepo
from fault_injector.errors import InjectorError
from fault_injector.faults.bad_deploy import PATCHES, VARIATIONS
from tests.unit.conftest import SHOPLITE, World
from tests.unit.fakes import NOW

EVERY = [change for changes in CHANGES.values() for change in changes]
HINTS = re.compile(
    r"bug|fault|break|broken|fail|fix|revert|roll|restore|baseline|decoy|harmless", re.IGNORECASE
)


@pytest.mark.parametrize("change", EVERY)
def test_versions_rotate_on_the_current_source(change: OrdinaryChange) -> None:
    text = original = (SHOPLITE / change.file).read_text("utf-8")
    seen = set()
    for _ in change.versions:
        text = change.next_version(text)
        ast.parse(text)
        seen.add(text)
    assert text == original
    assert len(seen) == len(change.versions)


def test_missing_line_is_an_error() -> None:
    with pytest.raises(InjectorError, match="no longer has"):
        CHANGES[Service.GATEWAY][0].next_version("something else")


@pytest.mark.parametrize("variation", VARIATIONS)
def test_breaking_patches_apply_after_every_ordinary_change(tmp_path: Path, variation: int) -> None:
    repo = DeployRepo(tmp_path / "repo")
    repo.sync(SHOPLITE, NOW)
    for change in EVERY:
        text = (repo.path / change.file).read_text("utf-8")
        repo.commit_files({change.file: change.next_version(text)}, "change", NOW)
    tree = repo.git("rev-parse", "main^{tree}")
    sha = repo.commit_patch(PATCHES / f"bad_deploy_v{variation}.patch", "change", NOW, announce=print)
    repo.undo(sha, "change", NOW, announce=print)
    assert repo.git("rev-parse", "main^{tree}") == tree


def test_messages_are_neutral_and_never_look_like_a_source_update() -> None:
    texts = [message.format(service=service) for message in MESSAGES for service in Service]
    assert len(set(texts)) == len(texts)
    assert not [text for text in texts if HINTS.search(text) or text.startswith(RELEASE_PREFIX)]


@pytest.mark.parametrize("service", Service)
def test_ordinary_releases_often_touch_the_logic(service: Service) -> None:
    files = [change.file for change in CHANGES[service]]
    assert files.count(f"src/shoplite/{service}/service.py") >= 2


def test_ordinary_releases_change_one_or_several_places(shop: World) -> None:
    repo, places = shop.ctx.deployer.repo, set()
    deployer = replace(shop.ctx.deployer, rng=random.Random(3))  # noqa: S311 - reproducible, not security
    for _ in range(8):
        sha = deployer.commit_change(Service.PAYMENTS)
        places.add(repo.git("show", "--format=", sha).count("\n@@ "))
    assert places == {1, 2}

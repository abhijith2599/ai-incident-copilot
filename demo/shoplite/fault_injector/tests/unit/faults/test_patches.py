"""The patches against the current ShopLite source."""

import ast
import re
import runpy
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from fault_injector.deploy_repo import DeployRepo
from fault_injector.faults.bad_deploy import PATCHES, VARIATIONS
from tests.unit.conftest import SHOPLITE
from tests.unit.fakes import NOW

HINTS = re.compile(r"bug|fault|inject|incident|break|broken|error|wrong|fail", re.IGNORECASE)


@pytest.fixture
def repo(tmp_path: Path) -> DeployRepo:
    repo = DeployRepo(tmp_path / "repo")
    repo.sync(SHOPLITE, NOW)
    return repo


@pytest.mark.parametrize("variation", VARIATIONS)
def test_every_patch_applies_to_one_service_only(repo: DeployRepo, variation: int) -> None:
    chosen = VARIATIONS[variation]
    sha = repo.commit_patch(PATCHES / f"bad_deploy_v{variation}.patch", "change", NOW, announce=print)
    changed = repo.git("diff", "--name-only", f"{sha}~1", sha).split()
    assert changed == [f"src/shoplite/{chosen.service}/service.py"]
    ast.parse((repo.path / changed[0]).read_text("utf-8"))


@pytest.mark.parametrize("variation", VARIATIONS)
def test_patch_is_neutral(variation: int) -> None:
    lines = (PATCHES / f"bad_deploy_v{variation}.patch").read_text("utf-8").splitlines()
    added = [line for line in lines if line.startswith("+")]
    assert not [text for text in added if HINTS.search(text)]
    assert all(any(marker in line for line in added) for marker in VARIATIONS[variation].markers)


def _round_amount(service_file: Path, constants: dict[str, object]) -> Callable[[Decimal], Decimal]:
    """Load only the rounding code: the module itself needs ShopLite's dependencies."""
    module = ast.parse(service_file.read_text("utf-8"))
    wanted = ("from decimal", "HALF_CENT =", "MONEY_CONTEXT =", "def round_amount")
    module.body = [node for node in module.body if ast.unparse(node).startswith(wanted)]
    namespace = dict(constants)
    exec(compile(module, str(service_file), "exec"), namespace)  # noqa: S102 - our own source file
    return namespace["round_amount"]  # type: ignore[return-value]  # exec gives untyped names


@pytest.mark.parametrize(("variation", "failing"), [(1, 11), (2, 3)])
def test_share_of_products_that_cannot_be_bought(repo: DeployRepo, variation: int, failing: int) -> None:
    repo.commit_patch(PATCHES / f"bad_deploy_v{variation}.patch", "change", NOW, announce=print)
    constants = runpy.run_path(str(repo.path / "src/shoplite/common/constants.py"))
    round_amount = _round_amount(repo.path / "src/shoplite/payments/service.py", constants)
    results = []
    for _, _, price in constants["SEED_PRODUCTS"]:
        exact = price * constants["TAX_MULTIPLIER"]
        try:
            assert round_amount(exact) == round(exact, 2)
            results.append(True)
        except (KeyError, ArithmeticError):
            results.append(False)
    assert (results.count(False), len(results)) == (failing, 20)

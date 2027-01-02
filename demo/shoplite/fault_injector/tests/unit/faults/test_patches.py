"""The patches against the current ShopLite source."""

import ast
import asyncio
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

# The release that keeps a connection; its change is in the database code.
LEAKING = 5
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
    file = "repository.py" if variation == LEAKING else "service.py"
    assert changed == [f"src/shoplite/{chosen.service}/{file}"]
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


@pytest.mark.parametrize(("variation", "failing"), [(1, 11), (2, 19)])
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
    # The error alert needs more than 20 % of the checkouts; one odd order in 25 s hardly dilutes them.
    checkouts_per_s, odd_per_s = 0.6, 1 / 25
    assert failing / 20 * checkouts_per_s / (checkouts_per_s + odd_per_s) > 0.2


class _Connection:
    async def execute(self, *_args: object) -> None:
        """The update."""

    async def fetchrow(self, *_args: object) -> dict[str, object]:
        return {"payment_id": "p", "order_id": "o", "amount": 1, "status": "charged"}


class _Pool:
    """Counts what is out; `acquire` and `release` behave like the pool of five."""

    def __init__(self) -> None:
        self.free = 5

    async def acquire(self, *, timeout: float) -> _Connection:  # noqa: ASYNC109 - asyncpg
        if not self.free:
            raise TimeoutError
        self.free -= 1
        return _Connection()


def test_five_charges_use_up_the_pool(repo: DeployRepo) -> None:
    repo.commit_patch(PATCHES / f"bad_deploy_v{LEAKING}.patch", "change", NOW, announce=print)
    source = (repo.path / "src/shoplite/payments/repository.py").read_text("utf-8")
    (repository,) = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == "PgPaymentRepository"
    ]
    (method,) = [
        node
        for node in repository.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "mark_charged"
    ]
    method.returns = None
    for argument in method.args.args:
        argument.annotation = None
    namespace: dict[str, object] = {
        "MARK_CHARGED": "",
        "SELECT_BY_ORDER": "",
        "POOL_ACQUIRE_TIMEOUT_S": 0.5,
        "Payment": dict,
    }
    exec(compile(ast.Module([method], []), "repository.py", "exec"), namespace)  # noqa: S102 - our source
    pool = _Pool()
    owner = type("Repository", (), {"_pool": pool})()
    for _ in range(5):
        asyncio.run(namespace["mark_charged"](owner, "o", 1))  # type: ignore[operator]
    assert pool.free == 0
    with pytest.raises(TimeoutError):
        asyncio.run(namespace["mark_charged"](owner, "o", 1))  # type: ignore[operator]

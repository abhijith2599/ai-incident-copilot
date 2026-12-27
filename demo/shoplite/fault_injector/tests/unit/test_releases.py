import re

import pytest

from fault_injector.cli import main
from fault_injector.constants import FaultId, Service
from fault_injector.faults.registry import FAULTS
from fault_injector.locking import exclusive_lock
from tests.unit.conftest import World

# `default` is an ordinary word. Everything else here would tell the reader that failures are staged.
FORBIDDEN = re.compile(
    r"(?<!de)fault|inject|toxi|incident|copilot|chaos|sabotage|ground.?truth|eval\b|evals|snapshot"
    r"|locust|portfolio|abhijith|claude|codex|gemini|broken|\bbug",
    re.IGNORECASE,
)


def _state(world: World) -> tuple[str, str]:
    repo = world.ctx.deployer.repo
    return repo.git("rev-parse", "main"), repo.git("tag")


def test_setup_deploys_the_baseline_to_every_service(shop: World) -> None:
    repo = shop.ctx.deployer.repo
    (baseline,) = repo.commits()
    for service in Service:
        (record,) = repo.deploys(service)
        assert (record.sha, record.previous_sha) == (baseline.sha, None)
        assert shop.compose.live[service]["image"] == f"shoplite-{service}:{baseline.sha[:12]}"


def test_setup_is_idempotent(shop: World) -> None:
    before = _state(shop)
    assert main(["setup"]) == 0
    assert _state(shop) == before
    assert shop.compose.events == []


def test_setup_brings_back_containers_started_without_the_env_file(shop: World) -> None:
    shop.compose.live[Service.ORDERS]["image"] = "shoplite-orders:baseline"
    before = _state(shop)
    assert main(["setup"]) == 0
    assert shop.compose.recreated == [Service.ORDERS]
    assert _state(shop) == before


def test_interrupted_setup_continues_where_it_stopped(shop: World) -> None:
    repo = shop.ctx.deployer.repo
    for name in repo.git("tag", "--list", "deploy/gateway/*").split():
        repo.git("tag", "-d", name)
    assert main(["setup"]) == 0
    assert shop.compose.recreated == [Service.GATEWAY]


def test_setup_deploys_a_changed_source_everywhere(shop: World) -> None:
    source = shop.root / "demo/shoplite/src/shoplite/__init__.py"
    source.write_text('"""ShopLite, second edition."""\n', encoding="utf-8")
    assert main(["setup"]) == 0
    assert shop.ctx.deployer.repo.commits()[0].subject == "release: update services"
    assert set(shop.compose.recreated) == set(Service)


def test_release_ships_an_ordinary_change_and_survives_clear(shop: World) -> None:
    assert main(["release", "inventory"]) == 0
    shipped = shop.compose.live[Service.INVENTORY]["SHOPLITE_RELEASE_SHA"]
    assert shop.ctx.deployer.repo.commits()[0].sha == shipped
    assert main(["clear"]) == 0
    assert shop.compose.live[Service.INVENTORY]["SHOPLITE_RELEASE_SHA"] == shipped
    assert shop.records() == []


def test_release_of_the_faulty_service_is_refused(shop: World) -> None:
    assert main(["inject", "bad_deploy", "--variation", "1"]) == 0
    assert main(["release", "payments"]) == 1
    assert main(["release", "orders"]) == 0


def test_restart_replaces_the_container_and_changes_nothing_else(shop: World) -> None:
    before = (_state(shop), dict(shop.compose.live))
    assert main(["restart", "orders"]) == 0
    assert shop.compose.recreated == [Service.ORDERS]
    assert (_state(shop), shop.compose.live) == before


@pytest.mark.parametrize("command", [["setup"], ["release", "orders"], ["restart", "orders"]])
def test_refused_while_another_run_holds_the_lock(shop: World, command: list[str]) -> None:
    with exclusive_lock(shop.workspace.lock):
        assert main(command) == 2


def test_release_history_never_hints_at_staged_failures(shop: World) -> None:
    """Runs everything the injector can do, then reads all the agent's git tools could reach."""
    for service in Service:
        assert main(["release", service]) == 0
    for fault_id in FaultId:
        for variation in FAULTS[fault_id].variations:
            assert main(["inject", fault_id, "--variation", str(variation)]) == 0
            assert main(["clear"]) == 0
    repo = shop.ctx.deployer.repo
    log = repo.git("log", "--all", "-p", "--stat", "--format=fuller", "--root")
    tags = repo.git("for-each-ref", "--format=%(refname) %(taggername) %(taggeremail) %(contents)")
    files = [p for p in repo.path.rglob("*") if p.is_file() and "objects" not in p.parts]
    names = [path.relative_to(repo.path).as_posix() for path in files]
    texts = [path.read_text("utf-8", errors="replace") for path in files]
    hits = [found[0] for text in (log, tags, *names, *texts) for found in FORBIDDEN.finditer(text)]
    assert hits == []
    assert not re.search(r"^\s+(Revert|release: (?!baseline))", log, re.MULTILINE)
    signed = [line for line in log.splitlines() if line.startswith(("Author:", "Commit:"))]
    people = {line.split(maxsplit=1)[1] for line in signed}
    assert people == {"shoplite-dev <dev@shoplite.example>"}
    dates = [line for line in log.splitlines() if line.startswith(("AuthorDate:", "CommitDate:"))]
    assert dates
    assert all(line.endswith("+0000") for line in dates)

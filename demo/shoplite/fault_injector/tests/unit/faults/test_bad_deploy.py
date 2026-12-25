import json

import pytest

from fault_injector.cli import main
from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.faults.bad_deploy import VARIATIONS, BadDeploy, active_changes
from fault_injector.incident import format_utc
from tests.unit.conftest import World


def _command(variation: int = 1) -> list[str]:
    return ["inject", "bad_deploy", "--variation", str(variation)]


def _sha(world: World, service: Service) -> str:
    return world.compose.live[service]["SHOPLITE_RELEASE_SHA"]


def test_needs_setup(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(_command()) == 1
    assert "run `setup` first" in capsys.readouterr().err
    assert world.records() == []


def test_v1_commits_patch_builds_and_recreates_payments(shop: World) -> None:
    baseline = _sha(shop, Service.PAYMENTS)
    result = BadDeploy().inject(shop.ctx, 1)
    repo = shop.ctx.deployer.repo
    head = repo.commits()[0]
    assert head.subject == "refactor rounding helper"
    assert shop.compose.events == ["build payments", "recreate payments"]
    assert _sha(shop, Service.PAYMENTS) == head.sha
    deployed = repo.last_deploy(Service.PAYMENTS)
    assert deployed is not None
    assert (deployed.sha, deployed.previous_sha) == (head.sha, baseline)
    assert format_utc(result.started_at) == format_utc(deployed.deployed_at)


@pytest.mark.parametrize("variation", VARIATIONS)
def test_expected_action_is_rollback_to_previous_sha(shop: World, variation: int) -> None:
    service = VARIATIONS[variation].service
    baseline = _sha(shop, service)
    result = BadDeploy().inject(shop.ctx, variation)
    assert result.root_cause_service == service
    assert result.expected_action == {"type": "rollback_service", "service": service, "sha": baseline}


def test_latest_deploy_is_not_always_the_culprit(shop: World) -> None:
    culprit_is_latest = []
    for variation, chosen in VARIATIONS.items():
        assert main(_command(variation)) == 0
        culprit_is_latest.append(shop.compose.recreated[-1] == chosen.service)
        assert main(["clear"]) == 0
    assert set(culprit_is_latest) == {True, False}


@pytest.mark.parametrize("variation", VARIATIONS)
def test_clear_redeploys_previous_sha_and_tags_it(shop: World, variation: int) -> None:
    repo, service = shop.ctx.deployer.repo, VARIATIONS[variation].service
    before = repo.git("show", f"main:src/shoplite/{service}/service.py")
    assert main(_command(variation)) == 0
    broken, baseline = repo.deploys(service)[:2]
    assert main(["clear"]) == 0
    rollback = repo.deploys(service)[0]
    assert (rollback.sha, rollback.previous_sha) == (baseline.sha, broken.sha)
    assert _sha(shop, service) == baseline.sha
    assert active_changes(repo) == []
    assert repo.git("show", f"main:src/shoplite/{service}/service.py") == before
    (record,) = shop.records()
    assert json.loads(record.read_text("utf-8"))["cleared_at"]


def test_the_same_variation_can_be_injected_again(shop: World) -> None:
    for _ in range(2):
        assert main(_command()) == 0
        assert main(["clear"]) == 0
    assert len(shop.records()) == 2


def test_clear_is_a_noop_without_a_bad_deploy(shop: World) -> None:
    assert not BadDeploy().clear(shop.ctx)
    assert shop.compose.recreated == []


@pytest.mark.parametrize("error", [InjectorError("unhealthy"), KeyboardInterrupt()])
def test_interrupted_rollout_is_undone(shop: World, error: BaseException) -> None:
    baseline = _sha(shop, Service.PAYMENTS)
    shop.compose.error = error
    assert main(_command()) == 1
    assert _sha(shop, Service.PAYMENTS) == baseline
    assert active_changes(shop.ctx.deployer.repo) == []
    assert shop.records() == []


def test_inject_refused_while_a_killed_run_left_its_release(shop: World) -> None:
    BadDeploy().inject(shop.ctx, 1)
    assert main(["inject", "toxiproxy_latency", "--variation", "1"]) == 1
    assert main(["clear"]) == 0
    assert main(["inject", "toxiproxy_latency", "--variation", "1"]) == 0


def test_redis_fault_keeps_the_deployed_release(shop: World) -> None:
    sha = _sha(shop, Service.INVENTORY)
    assert main(["inject", "bad_redis_url", "--variation", "1"]) == 0
    assert _sha(shop, Service.INVENTORY) == sha
    assert main(["clear"]) == 0
    assert _sha(shop, Service.INVENTORY) == sha

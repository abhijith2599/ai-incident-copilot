import json

import pytest

from fault_injector.changes import MESSAGES
from fault_injector.cli import main
from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.faults.bad_deploy import PATCHES, VARIATIONS, BadDeploy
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
    assert head.subject in {message.format(service="payments") for message in MESSAGES}
    assert list(shop.ctx.breaking.active()) == [head.sha]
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


@pytest.mark.parametrize("variation", VARIATIONS)
def test_clear_ships_a_release_without_the_change(shop: World, variation: int) -> None:
    repo, service = shop.ctx.deployer.repo, VARIATIONS[variation].service
    before = repo.git("show", f"main:src/shoplite/{service}/service.py")
    assert main(_command(variation)) == 0
    broken = repo.deploys(service)[0]
    assert main(["clear"]) == 0
    fixed = repo.deploys(service)[0]
    assert (fixed.sha, fixed.previous_sha) == (repo.head(), broken.sha)
    assert _sha(shop, service) == fixed.sha
    assert repo.commits()[0].subject in {message.format(service=service) for message in MESSAGES}
    assert shop.ctx.breaking.active() == {}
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
    assert shop.ctx.breaking.active() == {}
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


def test_clear_leaves_no_trace_in_the_next_diff_of_another_service(shop: World) -> None:
    assert main(_command()) == 0
    assert main(["release", "gateway"]) == 0
    assert main(["clear"]) == 0
    assert main(["release", "gateway"]) == 0
    repo = shop.ctx.deployer.repo
    latest = repo.deploys(Service.GATEWAY)[0]
    assert "HALF_CENT" not in repo.git("diff", str(latest.previous_sha), latest.sha)


def test_a_commit_that_was_never_published_is_forgotten(shop: World) -> None:
    repo, before = shop.ctx.deployer.repo, _sha(shop, Service.PAYMENTS)

    def killed(sha: str) -> None:
        shop.ctx.breaking.add(sha)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        repo.commit_patch(PATCHES / "bad_deploy_v1.patch", "change", shop.ctx.now(), announce=killed)
    head = repo.head()
    assert main(["status"]) == 0
    assert main(["clear"]) == 0
    assert (repo.head(), _sha(shop, Service.PAYMENTS)) == (head, before)
    assert shop.ctx.breaking.active() == {}


def test_clear_continues_after_it_was_killed_between_commit_and_deploy(shop: World) -> None:
    assert main(_command()) == 0
    shop.compose.error = InjectorError("docker is gone")
    assert main(["clear"]) == 1
    commits = len(shop.ctx.deployer.repo.commits())
    assert main(["clear"]) == 0
    assert len(shop.ctx.deployer.repo.commits()) == commits
    assert _sha(shop, Service.PAYMENTS) == shop.ctx.deployer.repo.head()

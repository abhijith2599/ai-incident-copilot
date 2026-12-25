import json
import re
from pathlib import Path

import pytest

from fault_injector.cli import main
from fault_injector.constants import FaultId, Service
from fault_injector.errors import InjectorError
from fault_injector.ground_truth import GroundTruth
from tests.unit.conftest import World
from tests.unit.fakes import CONTAINER_START

LATENCY = ["inject", "toxiproxy_latency", "--variation", "1"]
REDIS = ["inject", "bad_redis_url", "--variation", "1"]


def _assert_untouched(world: World) -> None:
    assert world.records() == []
    assert world.toxiproxy.toxics == {}
    assert world.ctx.runtime_env.values() == {}
    assert world.stack.readiness_problems() == []


@pytest.mark.parametrize("command", [LATENCY, REDIS])
def test_inject_writes_only_allowed_paths(world: World, command: list[str]) -> None:
    before = world.files()
    assert main(command) == 0
    after = world.files()
    changed = {name for name, text in after.items() if before.get(name) != text}
    (record,) = world.records()
    assert changed <= {f"evals/ground_truth/{record.name}", "data/shoplite-runtime/demo.env"}
    assert set(before) <= set(after)


@pytest.mark.parametrize("fault_id", FaultId)
@pytest.mark.parametrize("variation", ["1", "2", "3", "4"])
def test_runtime_env_never_names_fault(world: World, fault_id: FaultId, variation: str) -> None:
    assert main(["inject", fault_id, "--variation", variation]) == 0
    text = world.ctx.runtime_env.ensure().read_text("utf-8")
    assert not [word for word in (*FaultId, "inc-", "fault", "toxi") if word in text]


def test_inject_prints_incident_id_and_started_at(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(LATENCY) == 0
    line = capsys.readouterr().out.strip()
    assert re.match(
        r"^incident_id=inc-20261225T160000Z-[0-9a-f]{6} started_at=2026-12-25T16:42:07\.123Z$", line
    )


def test_json_output_matches_the_record(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([*REDIS, "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    (path,) = world.records()
    record = GroundTruth.model_validate_json(path.read_text("utf-8"))
    assert printed == {"incident_id": path.stem, "started_at": "2026-12-25T16:41:58.079Z"}
    assert abs((record.started_at - CONTAINER_START).total_seconds()) < 0.001


def test_inject_refused_when_incident_open(world: World) -> None:
    assert main(LATENCY) == 0
    before = world.files()
    assert main(REDIS) == 2
    assert world.files() == before


def test_inject_refused_when_another_checkout_left_a_fault(world: World) -> None:
    world.toxiproxy.toxics["gateway_to_orders"] = (5, 0)
    assert main(LATENCY) == 1
    assert world.records() == []
    assert world.toxiproxy.toxics == {"gateway_to_orders": (5, 0)}


def test_inject_refused_when_stack_is_unhealthy(world: World) -> None:
    world.stack.is_broken = True
    assert main(REDIS) == 1
    assert world.compose.recreated == []


def test_failed_inject_rolls_back_and_writes_nothing(world: World) -> None:
    world.toxiproxy.add_error = InjectorError("Toxiproxy answered 500")
    assert main(LATENCY) == 1
    assert world.toxiproxy.resets == 1
    _assert_untouched(world)


@pytest.mark.parametrize("error", [InjectorError("unhealthy"), KeyboardInterrupt()])
def test_failed_or_interrupted_recreate_is_undone(world: World, error: BaseException) -> None:
    world.compose.error = error
    assert main(REDIS) == 1
    assert world.compose.recreated == [Service.INVENTORY, Service.INVENTORY]
    _assert_untouched(world)


def test_fault_is_undone_when_the_record_cannot_be_written(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(root: Path, truth: GroundTruth) -> None:
        folder = root / "evals/ground_truth"
        folder.mkdir()
        (folder / f"{truth.incident_id}.json").write_text("{", encoding="utf-8")
        raise KeyboardInterrupt

    monkeypatch.setattr("fault_injector.injector.write_ground_truth", interrupted)
    assert main(REDIS) == 1
    _assert_untouched(world)


def test_failed_rollback_is_reported(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.toxiproxy.add_error = InjectorError("first problem")
    world.toxiproxy.reset_error = InjectorError("second problem")
    assert main(LATENCY) == 1
    message = capsys.readouterr().err
    assert "first problem" in message
    assert "second problem" in message


def test_clear_closes_the_incident_and_can_be_repeated(world: World) -> None:
    assert main(REDIS) == 0
    assert main(["clear"]) == 0
    (path,) = world.records()
    closed = path.read_text("utf-8")
    assert json.loads(closed)["cleared_at"] == "2026-12-25T16:42:07.123Z"
    assert main(["clear"]) == 0
    assert path.read_text("utf-8") == closed
    assert world.stack.readiness_problems() == []


def test_clear_without_open_incident_is_noop_exit_0(world: World) -> None:
    assert main(["clear"]) == 0
    assert world.compose.recreated == []
    assert world.records() == []


def test_incident_stays_open_until_recovery_is_confirmed(world: World) -> None:
    assert main(LATENCY) == 0
    world.stack.is_broken = True
    assert main(["clear"]) == 1
    (path,) = world.records()
    assert json.loads(path.read_text("utf-8"))["cleared_at"] is None


def test_unknown_variation_is_usage_error(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["inject", "toxiproxy_latency", "--variation", "9"])
    assert caught.value.code == 2
    assert "1, 2, 3, 4" in capsys.readouterr().err


def test_status_changes_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(LATENCY) == 0
    capsys.readouterr()
    before = world.files()
    assert main(["status"]) == 0
    output = capsys.readouterr().out
    assert "inc-20261225T160000Z-" in output
    assert "toxiproxy_latency" not in output
    assert world.files() == before


def test_outside_the_repository_is_an_error(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
    assert main(["clear"]) == 1

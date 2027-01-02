import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fault_injector.constants import DecoyKind, FaultId
from fault_injector.errors import InjectorError
from fault_injector.ground_truth import (
    Circumstances,
    Decoy,
    GroundTruth,
    HostLoad,
    add_circumstances,
    close,
    read_ground_truth,
    write_ground_truth,
)
from shop_control.constants import Service

INCIDENT = "inc-20261225T160000Z-0a1b2c"
STARTED = datetime(2026, 12, 25, 16, 42, 7, 123456, tzinfo=UTC)


def _truth(incident_id: str = INCIDENT) -> GroundTruth:
    return GroundTruth(
        incident_id=incident_id,
        fault_id=FaultId.TOXIPROXY_LATENCY,
        variation=1,
        root_cause_service="inventory",
        root_cause="slow hop",
        expected_action={"type": "toxiproxy_disable", "proxy": "payments_to_inventory"},
        params={"latency_ms": 800},
        started_at=STARTED,
    )


def test_written_only_under_evals_ground_truth(tmp_path: Path) -> None:
    path = write_ground_truth(tmp_path, _truth())
    assert path.parent == tmp_path / "evals" / "ground_truth"
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [path]


def test_started_at_is_utc_with_z(tmp_path: Path) -> None:
    record = json.loads(write_ground_truth(tmp_path, _truth()).read_text("utf-8"))
    assert record["started_at"] == "2026-12-25T16:42:07.123Z"
    assert record["cleared_at"] is None
    assert record["schema_version"] == 2
    assert record["symptom_service"] == "gateway"


def test_circumstances_are_added_and_old_records_still_load(tmp_path: Path) -> None:
    path = write_ground_truth(tmp_path, _truth())
    old = json.loads(path.read_text("utf-8"))
    for name in ("seed", "decoys", "host", "counts_in_scores"):
        del old[name]
    path.write_text(json.dumps(old), "utf-8")
    assert read_ground_truth(path).counts_in_scores
    decoy = Decoy(kind=DecoyKind.RELEASE, service=Service.ORDERS, at=STARTED, sha="ab12")
    host = HostLoad(
        cpu_mean_percent=21.5, cpu_rolling_max_percent=60, cpu_fault_to_alert_percent=30, baseline_p95_ms=70
    )
    add_circumstances(path, Circumstances(seed=7, decoys=(decoy,), host=host, counts_in_scores=False))
    assert not read_ground_truth(path).counts_in_scores
    truth = read_ground_truth(path)
    assert (truth.seed, truth.started_at) == (7, _truth().started_at.replace(microsecond=123000))
    assert truth.host == host
    assert [(d.kind, d.service, d.sha) for d in truth.decoys] == [("release", "orders", "ab12")]


def test_refuses_overwrite(tmp_path: Path) -> None:
    write_ground_truth(tmp_path, _truth())
    with pytest.raises(InjectorError, match="already exists"):
        write_ground_truth(tmp_path, _truth())


def test_close_sets_cleared_at(tmp_path: Path) -> None:
    path = write_ground_truth(tmp_path, _truth())
    close(path, STARTED.replace(minute=50))
    record = json.loads(path.read_text("utf-8"))
    assert record["cleared_at"] == "2026-12-25T16:50:07.123Z"
    assert record["started_at"] == "2026-12-25T16:42:07.123Z"


def test_closing_twice_keeps_the_first_time(tmp_path: Path) -> None:
    path = write_ground_truth(tmp_path, _truth())
    close(path, STARTED.replace(minute=50))
    close(path, STARTED.replace(minute=59))
    assert '"cleared_at": "2026-12-25T16:50:07.123Z"' in path.read_text("utf-8")


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe"])
def test_unreadable_record_is_reported(tmp_path: Path, content: bytes) -> None:
    path = write_ground_truth(tmp_path, _truth())
    path.write_bytes(content)
    with pytest.raises(InjectorError, match="not a readable"):
        read_ground_truth(path)


def test_a_version_1_record_with_the_old_action_names_still_loads(tmp_path: Path) -> None:
    path = write_ground_truth(tmp_path, _truth())
    old = json.loads(path.read_text("utf-8"))
    for name in ("accepted_categories", "injected_texts"):
        del old[name]
    old["schema_version"] = 1
    path.write_text(json.dumps(old), "utf-8")
    truth = read_ground_truth(path)
    assert (truth.schema_version, truth.expected_action["type"]) == (1, "toxiproxy_disable")
    close(path, STARTED)
    assert json.loads(path.read_text("utf-8"))["schema_version"] == 1

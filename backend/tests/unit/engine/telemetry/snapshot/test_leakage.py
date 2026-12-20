import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks
from tests.unit.engine.telemetry.snapshot.conftest import FIXTURE_DIR


def _edit_json(path: Path, mutate: Callable[[Any], object]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_fixture_snapshot_is_clean() -> None:
    assert find_snapshot_leaks(FIXTURE_DIR) == []


def test_flags_forbidden_manifest_key(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "manifest.json", lambda d: d.update(root_cause_service="payments"))
    assert find_snapshot_leaks(fixture_copy) == ["manifest.json: forbidden key root_cause_service"]


def test_flags_forbidden_alert_label(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "alerts.json", lambda d: d[0]["labels"].update(fault="latency"))
    assert find_snapshot_leaks(fixture_copy) == ["alerts.json: forbidden key fault"]


def test_flags_ground_truth_string(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "deploys.json", lambda d: d[0].update(message="see evals/ground_truth/x"))
    assert find_snapshot_leaks(fixture_copy) == ["deploys.json: mentions ground_truth"]


def test_flags_non_opaque_directory_name(fixture_copy: Path) -> None:
    renamed = fixture_copy.rename(fixture_copy.parent / "inc-payments-bad-deploy")
    assert find_snapshot_leaks(renamed) == [
        "inc-payments-bad-deploy: directory name is not an opaque incident id"
    ]


def test_flags_symlink(fixture_copy: Path) -> None:
    link = fixture_copy / "link.json"
    try:
        link.symlink_to(fixture_copy / "alerts.json")
    except OSError:
        pytest.skip("symlinks need extra rights on this OS")
    assert "link.json: symlink" in find_snapshot_leaks(fixture_copy)

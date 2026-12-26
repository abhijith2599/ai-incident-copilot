from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from fault_injector.recording import exporter
from fault_injector.recording.exporter import Exporter
from tests.unit.fakes import NOW


def test_scripts_get_the_agreed_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(args: Sequence[str], env: Mapping[str, str], timeout_s: float) -> str:
        assert "VIRTUAL_ENV" not in env
        calls.append(list(args))
        return ""

    monkeypatch.setenv("VIRTUAL_ENV", "elsewhere")
    monkeypatch.setattr(exporter, "run", run)
    monkeypatch.setattr("shutil.which", lambda name: name)
    subject = Exporter(tmp_path)
    subject.export("inc-1", NOW)
    subject.check("inc-1", tmp_path / "answer.json", ["HALF_CENT"])
    export, leaks, gates = (" ".join(call) for call in calls)
    for option in (
        "--window-minutes 15",
        "--wait-after-alert 300",
        "--require-all",
        "--since 2026-12-25T16:42:07.123Z",
    ):
        assert option in export
    assert "check_snapshot_leakage.py --ground-truth" in leaks
    assert "check_recording.py --foreign HALF_CENT --ground-truth" in gates


@pytest.mark.parametrize(("answer", "is_dirty"), [("aac67e9\n", False), ("aac67e9-dirty\n", True)])
def test_dirty_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, is_dirty: bool) -> None:
    monkeypatch.setattr(exporter, "run", lambda *_args: answer)
    assert (Exporter(tmp_path).dirty_reason() is not None) == is_dirty

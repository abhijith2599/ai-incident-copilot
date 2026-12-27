from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from fault_injector.recording import exporter
from fault_injector.recording.exporter import Exporter
from fault_injector.recording.journal import Recording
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
    subject.check(Recording(incident_id="inc-1", root=tmp_path), "latency", ["HALF_CENT"])
    export, leaks, gates = (" ".join(call) for call in calls)
    for option in (
        "--window-minutes 15",
        "--wait-after-alert 300",
        "--require-all",
        "--since 2026-12-25T16:42:07.123Z",
    ):
        assert option in export
    assert "check_snapshot_leakage.py --ground-truth" in leaks
    assert "check_recording.py --symptom latency --foreign HALF_CENT --ground-truth" in gates


@pytest.mark.parametrize(("answer", "is_dirty"), [("", False), (" M README.md\n?? new.py\n", True)])
def test_dirty_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, is_dirty: bool) -> None:
    monkeypatch.setattr(exporter, "run", lambda *_args: answer)
    assert (Exporter(tmp_path).refusal() is not None) == is_dirty


def test_a_full_disk_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exporter, "run", lambda *_args: "")
    monkeypatch.setattr("shutil.disk_usage", lambda _path: SimpleNamespace(free=4 * 1024**3))
    assert "4.0 GB" in str(Exporter(tmp_path).refusal())
